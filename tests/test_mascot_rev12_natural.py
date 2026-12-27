"""rev12: the 3D JamBot stands on his feet, reacts to what the song is doing and to what he is saying, and only laughs at a joke.

* feet: every move of the director is played on the real skeleton (tests/js/mascot-harness.mjs) and the planted foot may not slide;
  the rev10 dance (tests/fixtures/mascot/music-dance-rev10.js) must FAIL the same limit, which is what makes the limit mean something;
* music: the leading instrument, the section and the energy pick the move; a broken cue sheet is refused, not repaired;
* talking: hands follow the voice, the words pick the gesture, and `laugh` cannot come from anything but something funny.
"""

import json
import pathlib
import subprocess
from concurrent.futures import ThreadPoolExecutor

REPO = pathlib.Path(__file__).resolve().parent.parent
MASCOT = REPO / "src" / "face" / "mascot"
HARNESS = REPO / "tests" / "js" / "mascot-harness.mjs"
GLB = MASCOT / "jambot-mascot.glb"
REV10 = REPO / "tests" / "fixtures" / "mascot" / "music-dance-rev10.js"
MOVES = ("nod", "thighTap", "groove", "shoulders", "stepTouch", "snap", "clap", "raise", "wave", "pump", "point", "rap", "sing", "heart", "hips",
         "skank", "airGuitar", "airDrums", "airKeys", "airHorn", "airBass")
MAX_DRIFT_CM = 6.0


def _node(script):
    r = subprocess.run(["node", "--no-warnings", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, f"STDOUT: {r.stdout}\nSTDERR: {r.stderr[-2500:]}"
    return r.stdout


def _play(js, **sc):
    sc = {"meta": {"genre": "Pop"}, "bpm": 104, "energy": 0.6, "lead": 2, "seconds": 9, **sc}
    r = subprocess.run(["node", "--no-warnings", str(HARNESS), str(js), str(GLB), json.dumps(sc)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2500:]
    return json.loads(r.stdout)


def test_feet_stay_where_they_stand_in_every_move():
    with ThreadPoolExecutor(3) as ex:
        res = dict(zip(MOVES, ex.map(lambda m: _play(MASCOT / "music-dance.js", force=m), MOVES)))
        old = _play(REV10, energy=0.7, meta={"genre": "Hip-Hop"})
    for m, r in res.items():
        assert set(r["move"]) == {m}
        assert r["metrics"]["planted_drift_max_cm"] <= MAX_DRIFT_CM, (m, r["metrics"]["planted_drift_max_cm"])
        assert r["max_step_cm"] < 14.0, (m, r["max_step_cm"])
        assert r["metrics"]["min_toe_height_cm"] > 0.5, (m, "foot through the floor")
    # the intro nod reaches the bones: the foot taps, the head bobs
    full = _play(MASCOT / "music-dance.js", force="nod", raw=True)
    bare = _play(MASCOT / "music-dance.js", force="nod", raw=True, bare=True)
    nod = full["pos"]

    def span(n):
        return (max(p[1] for p in nod[n]) - min(p[1] for p in nod[n])) * 100

    def tilt(run):
        return max(run["headPitch"]) - min(run["headPitch"])

    assert max(span("LeftToe_End"), span("RightToe_End")) > 1.0
    assert tilt(full) > tilt(bare) + 4, (tilt(full), tilt(bare), "degrees: the bob is his own, not the idle clip's")
    assert old["metrics"]["planted_drift_max_cm"] > MAX_DRIFT_CM, "control: the old dance slides"


def test_the_song_decides_what_he_does():
    out = _node(f"""
import assert from 'node:assert/strict';
import {{ Choreo, candidates }} from 'file://{MASCOT}/choreo.js';
import {{ SongContext, readCues }} from 'file://{MASCOT}/song-context.js';
const base = {{ beat: 0, tempo: 120, exact: true, energy: 0.6, kind: 'verse', next: '', toNext: 30, build: 0, lead: '', hit: 0, sing: false, left: 60, sec: 0, section: '', down: 0 }};
const run = (over, feel, n = 400) => {{ const c = new Choreo(), s = {{}}; for (let i = 0; i < n * 5; i++) {{ c.step(1 / 30, {{ ...base, ...over, beat: i / 15 }}, {{ feel, slow: false, soft: false, word: 0, amp: 0, canCapture: () => true }}); s[c.move] = (s[c.move] || 0) + 1; }} return s; }};
const top = (s) => Object.entries(s).sort((a, b) => b[1] - a[1])[0][0];
// whoever leads, he plays it
for (const [lead, move] of [['guitar', 'airGuitar'], ['drums', 'airDrums'], ['piano', 'airKeys'], ['horns', 'airHorn'], ['bass', 'airBass']]) assert.equal(top(run({{ kind: 'solo', lead }}, 'rock')), move, lead);
// the start of a song: small moves only, whatever the style
for (const feel of ['hiphop', 'rock', 'dance', 'chill']) for (const m of Object.keys(run({{ kind: 'intro', energy: 0.2 }}, feel))) assert.ok(['nod', 'thighTap', 'snap', 'hips', 'groove', 'shoulders', 'sing', 'heart'].includes(m), feel + ' intro: ' + m);
// a loud hook is not one motion repeated
assert.ok(Object.keys(run({{ kind: 'hook', energy: 0.9 }}, 'dance')).length >= 5);
// a tempo that hovers around the half-time limit, and a lead that flickers: he still finishes what he started
{{ const c = new Choreo(); let beat = 0, last = '', since = 0, shortest = 1e9; for (let i = 0; i < 3600; i++) {{ const tempo = 138 + 4 * Math.sin(i / 9); beat += tempo / 60 / 30; c.step(1 / 30, {{ ...base, kind: 'intro', energy: 0.3, tempo, beat, lead: i % 40 < 20 ? 'bass' : '' }}, {{ feel: 'dance', slow: false, soft: false, word: 0, amp: 0, canCapture: () => true }}); if (c.move !== last) {{ if (last) shortest = Math.min(shortest, (i - since) / 30); last = c.move; since = i; }} }} assert.ok(shortest >= 2, 'changed his mind after ' + shortest.toFixed(2) + ' s'); }}
// cue sheet: good one read, broken ones refused
assert.equal(readCues(null), null); assert.equal(readCues('x'), null); assert.equal(readCues({{ v: 99 }}), null); assert.equal(readCues([]), null);
const ctx = new SongContext(); assert.ok(!ctx.setCues({{ v: 99, beats: [1, 2] }})); assert.equal(ctx.cues, null);
console.log('SONG OK');
""")
    assert "SONG OK" in out


def test_a_pause_is_not_a_slow_device_and_a_slow_device_is_noticed():
    out = _node(f"""
import assert from 'node:assert/strict';
import {{ Governor }} from 'file://{MASCOT}/governor.js';
const g = new Governor(); let now = 1000, last = 0, slow = 0; const run = (ms, step) => {{ for (let t = 0; t < ms; t += step) {{ now += step; if (g.frame(now, last)) slow++; last = now; }} }};
run(5000, 34); now += 60000; last = 0; run(5000, 34); now += 60000; last = 0; run(5000, 34); assert.equal(slow, 0, 'a canvas page was open: not slow');
now += 900; run(1000, 34); assert.equal(slow, 0, 'one stall (shaders compiling) is not slow');
run(5000, 70); assert.ok(slow >= 1, 'control: 14 frames a second is slow');
slow = 0; run(9000, 600); assert.ok(slow >= 1, 'control: two frames a second is slow, not a row of stalls');
for (const beat of [[600, 33], [450, 33], [900, 33, 33], [500, ...Array(20).fill(70)]]) {{ slow = 0; for (let t = 0, i = 0; t < 20000; i++) {{ const d = beat[i % beat.length]; run(d, d); t += d; }} assert.ok(slow >= 1, 'stalls that keep coming are a slow device: ' + beat.slice(0, 3)); }}
console.log('GOVERNOR OK');
""")
    assert "GOVERNOR OK" in out


def test_leaving_the_tab_or_opening_a_page_keeps_the_picture_quality():
    """the engine's own frame() and onVis(), with a browser that holds the requested frame while the tab is hidden"""
    out = _node(f"""
import assert from 'node:assert/strict'; import fs from 'node:fs';
import {{ Governor }} from 'file://{MASCOT}/governor.js';
const src = fs.readFileSync('{MASCOT}/engine.js', 'utf8'), a = src.indexOf('  const governor = new Governor();'), b = src.indexOf('\\n', src.indexOf('  const onVis = ')); assert.ok(a > 0 && b > a);
const make = new Function('Governor', 'env', `let raf = null, stopped = false, pollT = null, last = 0, dpr = 2, dprDropped = false, FW = 1, FH = 1, OBS = [], chromeKey = '', crect, appState = 'idle'; const FRAME_MS = 32, reduced = false, t0 = 0;
 const {{ document, requestAnimationFrame, setTimeout, performance }} = env, st = {{ tier: 0, frames: 0, dpr: 2 }}, rig = {{ setSize() {{}}, dropShadows() {{}}, update() {{}}, render() {{}} }}, dance = {{ step(dt) {{ st.jump = Math.max(st.jump || 0, dt); }} }}, canvas = {{}};
 const behave = () => {{}}, act = () => {{}}, paintFace = () => false, asked = null, holdDance = () => {{}}, layout = () => {{}}, freeRect = () => ({{ key: '' }});
 ${{src.slice(a, b)}}
 return {{ onVis, st, start() {{ raf = requestAnimationFrame(frame); }} }};`);
for (const mode of ['tab', 'page', 'slow']) {{
  let q = null, poll = null, now = 1000; const cls = new Set(), document = {{ hidden: false, body: {{ classList: {{ contains: (c) => cls.has(c) }} }} }};
  const h = make(Governor, {{ document, requestAnimationFrame: (f) => {{ q = f; return 1; }}, setTimeout: (f) => {{ poll = f; return 2; }}, performance: {{ now: () => now }} }});
  const play = (ms, step = 34) => {{ for (let t = 0; t < ms; t += step) {{ now += step; if (poll) {{ const p = poll; poll = null; p(); }} if (q) {{ const f = q; q = null; f(now); }} }} }};
  h.start(); play(5000);
  for (let n = 0; n < 3; n++) {{
    if (mode === 'tab') {{ document.hidden = true; h.onVis(); now += 60000; document.hidden = false; h.onVis(); }}
    if (mode === 'page') {{ cls.add('canvas-active'); play(60000); cls.delete('canvas-active'); }}
    play(3000, mode === 'slow' ? 80 : 34);
  }}
  assert.ok(h.st.frames > 200 || mode === 'slow', mode + ': he keeps moving');
  if (mode === 'page') {{ const at = h.st.frames; cls.add('canvas-active'); play(5000); assert.ok(h.st.frames - at < 3, 'under a page nothing is drawn'); cls.add('character-over'); play(5000); assert.ok(h.st.frames - at > 100, 'in front of a video he keeps moving'); cls.clear(); }}
  if (mode === 'slow') assert.ok(h.st.tier >= 1, 'control: a slow device is noticed'); else assert.equal(h.st.tier, 0, mode + ': quality kept'); assert.ok(h.st.jump < 1, mode + ': the time away is not played back in one frame: ' + h.st.jump);
}}
console.log('PAUSES OK');
""")
    assert "PAUSES OK" in out


def test_nothing_of_one_song_stays_for_the_next():
    out = _node(f"""
import assert from 'node:assert/strict';
import {{ MusicDance }} from 'file://{MASCOT}/music-dance.js';
const sheet = {{ v: 1, duration: 120, bpm: 100, beats: Array.from({{ length: 200 }}, (_, i) => i * 0.6), sections: [{{ t0: 0, t1: 120, kind: 'solo' }}], leads: [{{ t0: 0, t1: 120, inst: 'guitar' }}], hits: [] }};
const tel = {{ active: true, track: 'a.mp3', meta: {{ genre: 'Rock' }}, bass: .5, subBass: .5, lowMid: .3, mid: .3, highMid: .2, treble: .2, fullBass: .5, energy: .5, isBeat: false, beatCount: 0, bpm: 100, currentTime: 30, duration: 120 }};
globalThis.window = {{ __musicTelemetry: tel }}; const rig = {{ bones: {{}}, has: () => true, fits: () => true, rot() {{}}, play: () => 0, setCapture: () => false }};
const d = new MusicDance(); d.step(.033, false, rig); assert.ok(d.song.setCues(sheet)); d.step(.033, false, rig); assert.equal(d.song.now.lead, 'guitar'); assert.ok(d.song.now.exact);
// another recording under the same name (other length): the sheet is not its own; back to the right length: used again
tel.duration = 171; d.step(.033, false, rig); assert.equal(d.song.now.lead, ''); assert.ok(!d.song.now.exact);
tel.duration = 121; d.step(.033, false, rig); assert.equal(d.song.now.lead, 'guitar');
// a track with no name: an unknown song, not the previous one
tel.track = ''; tel.meta = null; d.step(.033, false, rig); assert.equal(d.song.cues, null); assert.equal(d.song.now.lead, '');
console.log('SONG CHANGE OK');
""")
    assert "SONG CHANGE OK" in out


def test_he_only_laughs_at_something_funny():
    eng = (MASCOT / "engine.js").read_text()
    pools = eng[eng.index("const REACTIONS"):eng.index("const REACTIONS") + 3500]
    ambient = pools[pools.index("ambient"):]
    ambient = ambient[ambient.index("beats: ["):ambient.index("]", ambient.index("beats: ["))]
    assert "laugh" not in ambient, ambient
    out = _node(f"""
import assert from 'node:assert/strict';
import {{ Acting, cueFor, GESTURES }} from 'file://{MASCOT}/acting.js';
const talk = (text, seconds) => {{ const a = new Acting(), clips = [], ges = new Set(); let max = 0; for (let i = 0; i < seconds * 30; i++) {{ const t = i / 30, amp = Math.max(0, Math.sin(t * 13)) * (t % 3.4 < 2.7 ? 1 : 0); const P = a.step(1 / 30, {{ state: 'speaking', amp, text: text(t) }}); if (a.wantClip) clips.push(a.wantClip); if (a.ges) ges.add(a.ges.name); max = Math.max(max, P.L_w); for (const k in P) assert.ok(isFinite(P[k]), k); }} return {{ clips, ges, max }}; }};
const lines = ['The roof estimate is ready and the crew starts on Monday.', 'Do you want me to send it to them today?', 'I am not sure about the second quote.', 'No, that one is not finished yet.', 'There are three jobs open in the whole area.'];
// ten minutes of ordinary talk, a new message every 20 s: hands move, he never laughs
const dull = talk((t) => Math.floor(t / 20) + ' ' + lines.concat(lines).slice(Math.floor(t / 20) % 5).join(' '), 600);
assert.ok(!dull.clips.includes('laugh'), 'laughed at nothing'); assert.ok(dull.ges.size >= 6, [...dull.ges].join()); assert.ok(dull.max > 0.8);
// the control: something funny does make him laugh
assert.ok(talk(() => 'Haha, that is hilarious. Anyway the crew is on the way.', 12).clips.includes('laugh'));
assert.equal(cueFor('Do you want it today?', 0.99).g, 'question'); assert.equal(cueFor("I'm not sure about that.", 0.99).g, 'shrug'); assert.equal(cueFor('The crew starts Monday.', 0.99), null);
for (const w of ['That is funny you should ask about the hat', 'Alabama has the haul', 'It is a challenge']) assert.notEqual((cueFor(w, 0.99) || {{}}).clip, 'laugh', w);
// listening and idle are quiet, never a recorded gag
for (const state of ['idle', 'listening', 'thinking']) {{ const a = new Acting(); for (let i = 0; i < 9000; i++) {{ a.step(1 / 30, {{ state, amp: 0, text: '' }}); assert.equal(a.wantClip, ''); }} }}
console.log('ACTING OK', Object.keys(GESTURES).length);
""")
    assert "ACTING OK" in out


def test_a_long_songs_loudness_runs_at_the_songs_own_speed():
    """A big sheet keeps one loudness value per second instead of two (sources.energy_hz "1"). Read at two, the curve was over at half time."""
    out = _node(f"""
import {{ SongContext }} from 'file://{MASCOT}/song-context.js';
const heard = (hz, at) => {{
  const c = new SongContext(); c.setCues({{ v: 1, duration: 200, energy: Array.from({{ length: 200 * hz }}, (_, i) => (i / hz >= 100 ? 100 : 0)), sources: hz === 1 ? {{ energy_hz: '1' }} : {{}} }});
  const live = {{ beat: 0, bpm: 100, energy: 0.3, style: '' }}; c.step(0.016, {{ currentTime: at, duration: 200 }}, null, live, 0);
  return Math.round(c.now.energy * 100);
}};
console.log(JSON.stringify([heard(2, 60), heard(1, 60), heard(2, 150), heard(1, 150)]));
""")
    assert json.loads(out) == [0, 0, 100, 100]

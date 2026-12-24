"""The movement list's saving logic (moves/marks.js) against a fake server with the route's merge rule, and Next under a filter."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

MOVES = Path(__file__).resolve().parent.parent / "src" / "face" / "mascot" / "moves"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

SCRIPT = """
import { createMarks, saveLine, LIMIT_MS } from 'file://%(moves)s/marks.js';
import { nextIn } from 'file://%(moves)s/catalog.js';
const tick = async () => { for (let i = 0; i < 40; i++) await null; };
const merge = (a, b) => { if (!a || !b || typeof a !== 'object' || typeof b !== 'object') return b; const o = { ...a }; for (const k in b) o[k] = k in a ? merge(a[k], b[k]) : b[k]; return o; };
function world(stored) {
  const w = { stored: structuredClone(stored), mode: 'ok', sent: [], timers: [], held: [] };
  w.request = async (method, body, o) => {
    if (method === 'POST') w.sent.push({ marks: JSON.parse(body).marks, keepalive: !!o.keepalive });
    if (w.mode === 'fail') throw new Error('down');
    if (w.mode === 'hang') return new Promise(() => {});
    const answer = () => { if (method === 'POST') w.stored = merge(w.stored, JSON.parse(body)); return structuredClone(w.stored); };
    if (w.mode === 'hold') return new Promise((res) => w.held.push(() => res(answer())));
    return answer();
  };
  w.tab = () => createMarks({ request: w.request, later: (f, ms) => { const t = { f, ms }; w.timers.push(t); return t; }, cancel: (t) => { const i = w.timers.indexOf(t); if (i >= 0) w.timers.splice(i, 1); } });
  w.fire = async () => { const t = w.timers.shift(); if (t) t.f(); await tick(); return t && t.ms; };
  return w;
}
const INFO = { name: 'Clap', group: 'His own moves' };
const OLD = { marks: { 'move:clap': { verdict: 'fix', note: 'hands miss' } } };
const out = {};
// one scene failing says so in its own test, not in all of them
const scene = async (name, f) => { try { out[name] = await f(); } catch (e) { out[name] = { broke: String(e) }; } };

await scene('early', async () => {
  const w = world(OLD), t = w.tab();                       // a tap before the marks were read, and after a failed read
  const before = t.set('move:clap', { verdict: 'good' }, INFO);
  w.mode = 'fail'; t.load(); await tick();
  const after = t.set('move:clap', { verdict: 'good' }, INFO), line = saveLine(t.state());
  w.mode = 'ok'; await w.fire();
  return { before, after, posts: w.sent.length, line, loaded: t.state().loaded, stored: w.stored.marks, empty: t.set('', { note: 'x' }, INFO) };
});

await scene('two', async () => {
  const w = world({}), a = w.tab(), b = w.tab(); a.load(); b.load(); await tick();      // a second tab that read before the first wrote
  a.set('move:clap', { note: 'hands miss' }, INFO); await tick();
  b.set('move:clap', { verdict: 'fix' }, INFO); await tick();
  return { stored: w.stored.marks['move:clap'], fields: Object.keys(w.sent[1].marks['move:clap']).sort() };
});

await scene('failed', async () => {
  const w = world({}), t = w.tab(); t.load(); await tick();    // a save fails, he goes on to the next one, it comes back
  w.mode = 'fail'; t.set('move:clap', { verdict: 'fix' }, INFO); await tick();
  const line = saveLine(t.state()), shown = t.of('move:clap').verdict, first = w.timers[0].ms;
  await w.fire(); const second = w.timers[0].ms;
  w.mode = 'ok'; t.set('move:bow', { verdict: 'good' }, INFO); await tick();
  return { line, shown, first, second, stored: w.stored.marks, after: saveLine(t.state()), timers: w.timers.length };
});

await scene('quick', async () => {
  const w = world({}), t = w.tab(); t.load(); await tick();    // two quick taps: not "Saved" while the second is still queued
  w.mode = 'hold'; t.set('a', { verdict: 'good' }, INFO); t.set('a', { verdict: 'fix' }, INFO); await tick();
  w.held.shift()?.(); await tick(); const between = saveLine(t.state()).text, shown = t.of('a').verdict;
  w.held.shift()?.(); await tick();
  return { between, shown, end: saveLine(t.state()).text, stored: w.stored.marks?.a?.verdict };
});

await scene('hung', async () => {
  const w = world({}), t = w.tab(); t.load(); await tick();    // a request that never answers
  w.mode = 'hang'; t.set('a', { verdict: 'good' }, INFO); await tick();
  const limit = await w.fire(), line = saveLine(t.state()).bad;
  w.mode = 'ok'; await w.fire();
  return { limit, want: LIMIT_MS, line, stored: w.stored.marks };
});

await scene('close', async () => {
  const w = world({}), t = w.tab(); t.load(); await tick();    // closing with a note the server has not confirmed
  w.mode = 'fail'; t.set('a', { note: 'last words' }, INFO); await tick();
  w.mode = 'ok'; t.leave(); await tick();
  return { last: w.sent.at(-1), stored: w.stored.marks.a && w.stored.marks.a.note };
});

// the page is hidden while a save is in flight: two requests out at once. `ruled`: the server drops an older number
function pair(ruled) {
  const w = world({}); w.seen = {};
  w.apply = (r) => {       // as the route does it: only a numbered request can be told to be out of date
    const [p, n] = Object.entries(r._seq || {})[0] || [];
    if (!(ruled && p && w.seen[p] >= n)) { w.stored = merge(w.stored, r); if (p) w.seen[p] = n; }
    return structuredClone(w.stored);
  };
  w.out = [];
  w.request = async (method, body) => {
    if (method !== 'POST') return structuredClone(w.stored);
    if (w.mode !== 'hold') return w.apply(JSON.parse(body));
    return new Promise((res) => w.out.push({ run() { this.answer = w.apply(JSON.parse(body)); return this; }, reply() { res(this.answer); } }));
  };
  return w;
}
const note = async (w, t) => { t.load(); await tick(); w.mode = 'hold'; t.set('a', { note: 'hand' }, INFO); await tick(); t.set('a', { note: 'hands miss' }, INFO); t.leave(); await tick(); w.mode = 'ok'; return w.out.splice(0); };
const end = (w, t) => ({ file: w.stored.marks?.a?.note, screen: t.of('a').note, text: saveLine(t.state()).text });

// no server rule here: the page alone must get both orders right
await scene('lateAnswer', async () => {
  const w = pair(false), t = w.tab(), [old, last] = await note(w, t);
  old.run(); last.run().reply(); await tick(); old.reply(); await tick();
  return end(w, t);
});
await scene('reordered', async () => {
  const w = pair(false), t = w.tab(), [old, last] = await note(w, t);
  last.run().reply(); await tick(); old.run().reply(); await tick();
  return end(w, t);
});
// given up on after the time limit, sent again, and only then does the first one reach the server
await scene('timedOut', async () => {
  const w = pair(true), t = w.tab(); t.load(); await tick();
  w.mode = 'hold'; t.set('a', { note: 'hand' }, INFO); await tick(); t.set('a', { note: 'hands miss' }, INFO); await w.fire();
  w.mode = 'ok'; await w.fire();
  w.out[0].run(); await tick();
  return end(w, t);
});
// hidden and shown again, then changed back: the older answer must not settle what a newer request still contradicts
await scene('backAgain', async () => {
  const w = pair(true), t = w.tab(); t.load(); await tick();
  w.mode = 'hold'; t.set('a', { note: 'one' }, INFO); await tick(); t.set('a', { note: 'two' }, INFO); t.leave(); t.set('a', { note: 'one' }, INFO); await tick();
  const [old, hidden] = w.out.splice(0);
  w.mode = 'ok'; old.run().reply(); await tick(); hidden.run().reply(); await tick();
  return end(w, t);
});

{ const order = ['a', 'b', 'c', 'd'];
  out.next = [nextIn(order, ['a', 'c', 'd'], 'b', 1), nextIn(order, ['a', 'c', 'd'], 'b', -1), nextIn(order, ['a', 'b'], 'd', 1), nextIn(order, ['c'], '', 1), nextIn(order, [], 'a', 1)]; }
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def got():
    res = subprocess.run(["node", "--input-type=module", "-e", SCRIPT % {"moves": MOVES}], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_no_tap_counts_before_the_marks_were_read(got):
    e = got["early"]
    assert (e["before"], e["after"], e["empty"], e["posts"], e["loaded"]) == (False, False, False, 0, True)
    assert e["line"]["bad"] and "could not be read" in e["line"]["text"]
    assert e["stored"] == {"move:clap": {"verdict": "fix", "note": "hands miss"}}


def test_a_second_tab_does_not_blank_the_note(got):
    assert got["two"]["stored"]["note"] == "hands miss" and got["two"]["stored"]["verdict"] == "fix"
    assert got["two"]["fields"] == ["at", "group", "name", "verdict"]


def test_a_failed_save_is_kept_and_retried(got):
    f = got["failed"]
    assert f["line"] == {"text": "Not saved yet. Check your connection, or sign in again.", "bad": True}
    assert f["shown"] == "fix" and f["second"] > f["first"]
    assert f["stored"]["move:clap"]["verdict"] == "fix" and f["stored"]["move:bow"]["verdict"] == "good"
    assert f["after"]["text"] == "Saved" and f["timers"] == 0


def test_saved_only_when_nothing_is_waiting(got):
    assert got["quick"] == {"between": "Saving", "shown": "fix", "end": "Saved", "stored": "fix"}


def test_a_request_that_hangs_does_not_block_the_next(got):
    h = got["hung"]
    assert h["limit"] == h["want"] == 15000 and h["line"]
    assert h["stored"]["a"]["verdict"] == "good"


def test_closing_sends_what_is_not_saved(got):
    assert got["close"]["last"]["keepalive"] and got["close"]["stored"] == "last words"


def test_next_under_a_filter_goes_on_from_its_place(got):
    assert got["next"] == ["c", "a", "a", "c", ""]


@pytest.mark.parametrize("scene", ["lateAnswer", "reordered", "timedOut"])
def test_an_older_request_never_wins(got, scene):
    assert got[scene] == {"file": "hands miss", "screen": "hands miss", "text": "Saved"}


def test_an_older_answer_does_not_settle_a_newer_change(got):
    assert got["backAgain"] == {"file": "one", "screen": "one", "text": "Saved"}

"""The beat game page in a real headless Chromium, against the stand-in of test_song_kit_browser.

The songs are clicks at 120 BPM. An audio worklet says to the sample where each click is, so where the
notes are drawn and when a robot player taps can be held against the sound itself. Skipped without
playwright, a browser or ffmpeg. PAGE=<file> serves another beat-game.html; SHOTS=<dir> keeps screenshots.
"""
import itertools
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Response, jsonify, request, send_file  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import test_song_kit_browser as kit_test  # noqa: E402
from routes import canvas  # noqa: E402
from test_song_kit_browser import SECONDS, SIZES, browser  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
SHEET = dict(kit_test.SHEET, energy=[60] * (SECONDS * 2), hits=[],
             sections=[{'t0': 0, 't1': 40, 'kind': 'verse'}, {'t0': 40, 't1': SECONDS, 'kind': 'verse'}])
LIVELY = dict(SHEET, energy=[25] * 40 + [60] * 40 + [95] * (SECONDS * 2 - 80), hits=[20.0, 33.0],
              sections=[{'t0': 0, 't1': 20, 'kind': 'intro'}, {'t0': 20, 't1': 40, 'kind': 'verse'},
                        {'t0': 40, 't1': SECONDS, 'kind': 'hook'}])
DRUMS = [{'pitch': (36, 38, 42, 45)[i % 4], 'start': i / 2, 'end': i / 2 + 0.1, 'velocity': 0.8}
         for i in range(1, SECONDS * 2 - 2)]
TUNE = [{'pitch': 60 + (i * 5) % 12, 'start': i / 4, 'end': i / 4 + (1.4 if i % 16 == 0 else 0.2), 'velocity': 0.6}
        for i in range(2, SECONDS * 4 - 8)]
# 60 BPM, all of it quiet: on easy one note in four seconds
SPARSE = dict(SHEET, bpm=60, downbeat=0, beats=list(range(SECONDS)), energy=[10] * (SECONDS * 2),
              sections=[{'t0': 0, 't1': 1.2, 'kind': 'intro'}, {'t0': 1.2, 't1': 4.4, 'kind': 'verse'},
                        {'t0': 4.4, 't1': 14, 'kind': 'bridge'}, {'t0': 14, 't1': SECONDS, 'kind': 'outro'}])
NAMES = ('clicks', 'midi', 'tune', 'lively', 'bare', 'silent', 'broken', 'sparse')


class Stub(kit_test.Stub):
    runs = itertools.count()

    def __init__(self, folder):
        super().__init__(folder)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', '20',
                        str(folder / 'silent.mp3')], check=True)
        (folder / 'broken.mp3').write_bytes(b'this is not audio ' * 400)

    def reset(self):
        super().reset()
        self.midi_made = set()
        self.fail = 0              # this many requests for the kept file are answered 500
        self.fail_writes = 0       # ... and this many of those that bring changes
        self.slow = []             # seconds each of the next requests waits before it is handled
        self.bodies = []           # what was sent to the kept file
        canvas._CANVAS_DATA_DIR = self.folder / f'data-{next(self.runs)}' / '_data'
        canvas._CANVAS_DATA_DIR.parent.mkdir()          # canvas-pages is always there

    def kept(self):
        files = sorted((canvas._CANVAS_DATA_DIR / 'beatgame').glob('device-*.json'))
        return files[0] if files else None

    def stored(self):
        return json.loads(self.kept().read_text()) if self.kept() else {}

    def kit(self, name):
        stem = name.split('.')[0]
        stems = {p: f'/stems/{p}.mp3' for p in ('vocal', 'instrumental')} if name in self.stems else {}
        sheet = {'clicks': SHEET, 'midi': SHEET, 'tune': None, 'lively': LIVELY, 'sparse': SPARSE}.get(stem)
        midi = [{'name': 'x.json', 'part': 'notes', 'url': f'/midi/{stem}.json'}] \
            if stem in ('midi', 'tune') or name in self.midi_made else []
        missing = [{'part': p, 'action': a, 'note': n} for p, have, a, n in (
            ('stems', stems, 'stem_separate', 'paid: 10 credits vocal + instrumental, 50 all stems'),
            ('midi', midi, 'midi', 'free; needs stems first')) if not have]
        return {'action': 'song_kit', 'filename': name, 'title': name, 'file': {'url': '/generated_music/' + name},
                'bpm': sheet and 120, 'cue': sheet and {'url': '/x', 'sheet': sheet}, 'lyrics': None, 'stems': stems,
                'midi': midi, 'cover_images': [], 'missing': missing}

    def app(self):
        app = super().app()
        view = app.view_functions
        real = view['suno']
        songs = [{'filename': f'{n}.mp3', 'title': n.title(), 'url': f'/generated_music/{n}.mp3',
                  'duration_seconds': SECONDS} for n in NAMES]

        def suno():
            body = request.get_json(silent=True) or {}
            action = body.get('action') or request.args.get('action')
            if action == 'list':
                return jsonify(songs=songs)
            if action == 'midi':
                self.posts.append(action)
                self.midi_made.add(body['filename'])
                return jsonify(action='complete')
            return real()

        def song(name):
            own = self.folder / name
            return send_file(own if name in ('silent.mp3', 'broken.mp3') else self.folder / 'mix.mp3', conditional=True)

        view['suno'], view['song'] = suno, song

        def data(path):
            body = request.get_json(silent=True)
            if request.method == 'POST':
                self.bodies.append(body)
            if self.slow:
                time.sleep(self.slow.pop(0))
            if self.fail:
                self.fail -= 1
                return jsonify(error='busy'), 500
            if body and self.fail_writes:
                self.fail_writes -= 1
                return jsonify(error='busy'), 500
            return (canvas.canvas_data_write if request.method == 'POST' else canvas.canvas_data)(path)
        view['data'] = data

        @app.route('/pages/beat-game.html')
        def game_page():
            return Response(Path(os.environ.get('PAGE') or ROOT / 'default-pages' / 'beat-game.html').read_text(),
                            mimetype='text/html')

        @app.route('/midi/<name>')
        def midi(name):
            instruments = [{'name': 'Drums', 'notes': DRUMS}] if name == 'midi.json' else [{'name': 'Lead Vocal', 'notes': TUNE}]
            return jsonify(state='complete', instruments=instruments)

        return app


@pytest.fixture(scope='module')
def stand_in(tmp_path_factory):
    stub = Stub(tmp_path_factory.mktemp('beat'))
    server = make_server('127.0.0.1', 0, stub.app(), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stub.url = f'http://127.0.0.1:{server.server_port}'
    yield stub
    server.shutdown()


@pytest.fixture
def stub(stand_in):
    stand_in.reset()
    return stand_in


class Player_:
    def __init__(self, browser, stub, size='desktop', **extra):
        self.context = browser.new_context(**SIZES[size], **extra)
        self.page = self.context.new_page()
        self.errors, self.size = [], size
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.on('console', lambda m: m.type == 'error' and self.errors.append(m.text))
        self.page.goto(stub.url + '/pages/beat-game.html')
        self.page.wait_for_selector('.track')

    def open(self, name, level=None):
        if not self.page.is_visible('#scr-list'):
            self.page.click('#setup-back')
        self.page.click(f'.track:has-text("{name}")')
        self.page.wait_for_function("!['Reading the song', 'Play'].includes($('start').textContent) || !$('start').disabled",
                                    timeout=30000)
        if level:
            self.page.click(f'#levels [data-level="{level}"]')
            self.page.wait_for_function(f"app.song.charts['{level}']", timeout=30000)

    def shot(self, name):
        if os.environ.get('SHOTS'):
            self.page.screenshot(path=f"{os.environ['SHOTS']}/{self.size}-{name}.png")


@pytest.fixture
def make(browser, stub):
    made = []

    def build(size='desktop', **extra):
        made.append(Player_(browser, stub, size, **extra))
        return made[-1]
    yield build
    for p in made:
        p.context.close()


# a recorder behind the player's output: says at which context time each click sounds
EARS = """async () => {
  await context.audioWorklet.addModule('/rec.js');
  const rec = new AudioWorkletNode(context, 'clicks', { channelCount: 2, channelCountMode: 'explicit', outputChannelCount: [2] });
  rec.connect(context.destination);
  player.output = rec;
  window.clicks = []; window.astray = [];
  rec.port.onmessage = e => {
    if (e.data[0] !== 0) return;
    window.clicks.push(e.data[1]);
    // how far from a click's place the player says it is when this one sounds: what slowing moved in the audio
    const at = player.positionAt(e.data[1]);
    window.astray.push((at - Math.round(at * 2) / 2) / player.rate);
  };
  window.volumes = {};
  const set = player.setVolume.bind(player);
  player.setVolume = (name, v) => { window.volumes[name] = v; set(name, v); };
}"""

# taps `late` seconds after every click it hears, on the lane of the note that is due
ROBOT = """late => {
  window.late = late;
  let done = 0;
  const tick = () => {
    const heard = player.heard;
    while (done < window.clicks.length && heard >= window.clicks[done] + window.late) {
      const after = heard - (window.clicks[done] + window.late);
      done++;
      if (app.screen !== 'play' || !game || after > 0.05) continue;
      const click = clockNow() - (after + window.late) * game.rate;          // song time of that click
      const due = game.notes.filter(n => n.state === 0 && Math.abs(n.t - click) < 0.2 * game.rate);
      for (const n of due) {
        press(n.lane, performance.now() - after * 1000);
        if (n.end) window.holding.push([n.lane, n.end]);
      }
    }
    window.holding = window.holding.filter(([lane, end]) => {
      if (app.screen === 'play' && clockNow() >= end) { release(lane); return false; }
      return true;
    });
    window.robot = setTimeout(tick, 3);
  };
  window.holding = [];
  tick();
}"""

# every note sprite that is drawn: when will (or did) it cross the line, by the audio clock
EYES = """() => {
  window.seen = [];
  const real = put;
  put = (s, x, y, scale) => {
    real(s, x, y, scale);
    const lane = view.notes.indexOf(s);
    if (lane < 0 || Math.abs(y - view.line) < 2 || y > view.line + 60) return;
    const speed = (view.line - view.top) / LEVELS[game.chart.level].look;      // pixels per second
    window.seen.push(player.heard + (view.line - y) / speed);
  };
}"""

SCORE = '({perfect: game.perfect, good: game.good, miss: game.miss, stray: game.stray})'


def delay(stored):
    """The delay in force in a kept file: the one set last."""
    return stored['delay'][max(stored['delay'], key=int)][0]


def nearest(seen, clicks):
    """(seconds from the click to the drawn crossing, which click) for every drawing near a click."""
    out = []
    for t in seen:
        d, i = min((abs(t - c), i) for i, c in enumerate(clicks))
        if d < 0.2:
            out.append((t - clicks[i], i))
    return out


def timing(page, since=0):
    """(worst and mean drawn crossing against the click, worst of the audio itself, worst of the page, drawings)"""
    got = page.evaluate('({seen: window.seen, clicks: window.clicks, astray: window.astray})')
    found = nearest(got['seen'], got['clicks'])
    error = [e for e, _ in found]
    return (max(map(abs, error)), sum(error) / len(error), max(map(abs, got['astray'][since:])),
            max(abs(e + got['astray'][i]) for e, i in found), len(error))


def ready(p, stub, name='Clicks', level='normal', speed=None, repeat=None):
    p.open(name, level)
    p.page.evaluate(EARS)
    if speed:
        p.page.fill('#speed', str(speed))
    if repeat is not None:
        p.page.select_option('#repeat', index=repeat)
    p.page.click('#start')
    p.page.wait_for_function('app.screen === "play" && player.playing && game')


def test_notes_cross_the_line_with_the_click_for_a_minute_and_after_a_pause(make, stub):
    p = make()
    ready(p, stub)
    page = p.page
    page.evaluate(EYES)
    page.evaluate(ROBOT, 0)
    page.wait_for_timeout(30000)
    page.click('#pause-btn')
    held = page.evaluate('player.time')
    page.wait_for_timeout(1500)
    assert page.evaluate('player.time') == held and not page.evaluate('player.playing')
    page.click('#resume')
    page.wait_for_timeout(33000)
    score = page.evaluate(SCORE)
    worst, mean, _, _, drawings = timing(page)
    print(f'\n  63 s with one pause: drawn crossing against the click: worst {worst * 1000:.1f} ms, '
          f'mean {mean * 1000:+.1f} ms over {drawings} drawings; robot {score}')
    assert drawings > 2000 and page.evaluate('window.clicks.length') > 110
    assert worst < 0.010
    assert score['miss'] == 0 and score['good'] == 0 and score['perfect'] > 100
    assert p.errors == []


@pytest.mark.parametrize('speed', [100, 70])
def test_a_repeated_part_and_a_slower_speed_keep_time(make, stub, speed):
    p = make()
    ready(p, stub, speed=speed, repeat=1)
    page = p.page
    page.evaluate('() => { const l = {a: 1.75, b: 9.75}; player.pause(); game.loop = l; player.setLoop(l);'
                  ' game.base = game.chart.notes.filter(n => n.t >= l.a && n.t < l.b - 0.05); game.notes = [];'
                  ' game.passes = 0; game.pass = 0; game.first = 0; extend(l.a + 8); go(l.a); }')
    page.evaluate(EYES)
    page.evaluate(ROBOT, 0)
    page.wait_for_timeout(int(27000 / speed * 100 / 1.25))
    got = page.evaluate('({pass: game.pass, rate: player.rate})')
    score = page.evaluate(SCORE)
    worst, mean, audio, own, drawings = timing(page)
    print(f'\n  speed {speed}%, part repeated {got["pass"]} times: crossing against the click: worst '
          f'{worst * 1000:.1f} ms, mean {mean * 1000:+.1f} ms; of that the stretched audio itself '
          f'{audio * 1000:.1f} ms, the page {own * 1000:.1f} ms; robot {score}')
    assert got['pass'] >= 2 and got['rate'] == speed / 100 and drawings > 500
    # the page keeps the player's clock; slowed at the same pitch, song-kit moves some sounds away from that clock
    assert own < 0.010
    assert worst < (0.010 if speed == 100 else 0.030)
    assert score['miss'] == 0 and score['good'] == 0 and score['perfect'] > 30
    assert page.evaluate('kept.scores') == {}
    page.click('#pause-btn')
    page.click('#finish')
    assert 'not kept' in page.inner_text('#res-line')
    assert p.errors == []


@pytest.mark.parametrize('late,offset,want', [(0, 0, 'perfect'), (0.08, 0, 'good'), (0.2, 0, 'miss'), (0.2, 0.2, 'perfect')])
def test_the_robot_is_marked_by_how_late_it_is(make, stub, late, offset, want):
    p = make()
    p.page.evaluate(f'kept.offset = {offset}')
    ready(p, stub, level='easy')
    p.page.evaluate(ROBOT, late)
    p.page.wait_for_timeout(12000)
    score = p.page.evaluate(SCORE)
    total = score['perfect'] + score['good'] + score['miss']
    print(f'\n  robot {int(late * 1000)} ms late, setting {int(offset * 1000)} ms: {score}')
    assert total >= 8 and score[want] == total, score
    assert p.errors == []


def test_a_held_note_let_go_early_is_missed(make, stub):
    p = make()
    ready(p, stub, level='normal')
    page = p.page
    hold = page.evaluate('game.notes.find(n => n.end)')
    assert hold and hold['end'] - hold['t'] >= 0.45
    page.evaluate("""t => new Promise(done => { const tick = () => { const n = game.notes.find(x => x.t === t);
      if (clockNow() >= t) { press(n.lane, performance.now()); setTimeout(() => { release(n.lane); done(); }, 120); }
      else setTimeout(tick, 3); }; tick(); })""", hold['t'])
    note = page.evaluate('t => game.notes.find(x => x.t === t)', hold['t'])
    assert note['state'] == 2 and note['broken'] is True
    assert p.errors == []


def test_a_missed_note_ducks_a_stem_and_it_comes_back(make, stub):
    p = make()
    ready(p, stub, level='easy')
    page = p.page
    gains = 'player.names.map(n => window.volumes[n]).sort()'
    assert page.evaluate(gains) == [1, 1]
    page.wait_for_function('game.miss > 0 && game.duck', timeout=15000)
    assert page.evaluate(gains) == [0.1, 1]
    page.click('#pause-btn')
    assert page.evaluate(gains) == [1, 1]
    assert p.errors == []


@pytest.mark.parametrize('size', SIZES)
def test_slow_speed_pause_going_back_and_starting_again(make, stub, size):
    p = make(size)
    ready(p, stub, speed=70)
    page = p.page
    page.evaluate(EYES)
    page.evaluate(ROBOT, 0)

    def stretch_of_play(what, seconds):
        since = page.evaluate('() => { window.seen = []; return window.clicks.length; }')   # the robot counts on them
        page.wait_for_timeout(int(seconds * 1000))
        worst, mean, audio, own, drawings = timing(page, since)
        score = page.evaluate(SCORE)
        clicks = page.evaluate('window.clicks.length') - since
        print(f'\n  {size} 70%, {what}: {clicks} clicks, worst {worst * 1000:.1f} ms (audio {audio * 1000:.1f}, '
              f'page {own * 1000:.1f}); {score}')
        assert clicks >= 4 and drawings > 100
        assert own < 0.010 and worst < 0.030
        assert score['miss'] == 0 and score['good'] == 0 and score['perfect'] >= 3

    stretch_of_play('from the start', 9)

    # pause in the middle: silence, and the song stays where it was
    page.click('#pause-btn')
    held = page.evaluate('player.time')
    page.wait_for_timeout(300)
    silent_from = page.evaluate('window.clicks.length')
    page.wait_for_timeout(2000)
    assert page.evaluate('window.clicks.length') == silent_from and page.evaluate('player.time') == held

    # resume goes back onto the beat before
    page.click('#resume')
    assert page.evaluate('game.from') <= held
    stretch_of_play('after a pause', 8)

    # going back a long way, paused and started again there as the page does (count-in first)
    page.evaluate('() => { player.pause(); window.holding = []; for (const n of game.notes) if (n.t >= 3.2) { n.state = 0; n.missed = n.broken = false; }'
                  ' game.first = game.notes.findIndex(n => n.t >= 3.2); go(3.2); }')
    assert page.evaluate('player.time') < 3.2
    stretch_of_play('after going back to 0:03', 8)

    # start again from the pause screen, in the middle of the song
    page.click('#pause-btn')
    page.click('#restart')
    page.wait_for_function('app.screen === "play" && player.playing')
    assert page.evaluate('player.time') < 0 and page.evaluate(SCORE)['perfect'] == 0
    stretch_of_play('after start again', 9)

    assert p.errors == []


def test_leaving_the_tab_pauses(make, stub):
    p = make()
    ready(p, stub)
    page = p.page
    page.wait_for_timeout(2500)
    page.evaluate("() => { Object.defineProperty(document, 'hidden', {get: () => true, configurable: true});"
                  " document.dispatchEvent(new Event('visibilitychange')); }")
    assert page.is_visible('#scr-pause') and not page.evaluate('player.playing')
    assert p.errors == []


def test_the_timing_test_finds_the_delay_and_keeps_it(make, stub):
    p = make('phone')
    page = p.page
    page.click('#open-timing')
    page.click('#timing-start')
    page.evaluate("""() => { let i = 0; const tick = () => {
      if (!tapTest.clicks.length) return;
      const heard = player.heard, c = tapTest.clicks[i];
      if (c && heard >= c.at + 0.18) { tapAlong(performance.now() - (heard - c.at - 0.18) * 1000); i++; }
      setTimeout(tick, 3); }; tick(); }""")
    p.shot('timing')
    page.wait_for_function("$('timing-note').textContent.startsWith('Saved')", timeout=20000)
    offset = page.evaluate('kept.offset')
    print(f'\n  timing test with taps 180 ms late: {offset * 1000:.0f} ms')
    assert abs(offset - 0.18) <= 0.015
    page.click('#scr-timing .delay-more')
    page.wait_for_timeout(600)
    page.reload()
    page.wait_for_selector('.track')
    page.wait_for_function('kept.tested')
    assert abs(page.evaluate('kept.offset') - offset - 0.01) < 0.0051
    assert abs(delay(stub.stored()) - offset - 0.01) < 0.0051
    assert p.errors == []


CHECK = """([chart, L]) => {
  const bad = [], n = chart.notes;
  for (let i = 0; i < n.length; i++) {
    const a = n[i];
    if (!(a.lane >= 0 && a.lane < L.lanes)) bad.push('lane ' + a.lane);
    if (a.end && !L.holds) bad.push('hold on easy');
    if (a.end && a.end - a.t < 0.449) bad.push('short hold');
    let together = 0;
    for (let j = i + 1; j < n.length; j++) {
      const b = n[j], d = b.t - a.t;
      if (d < 0) bad.push('order');
      if (d === 0) { together++; if (!L.chords || a.lane === b.lane || a.end || b.end) bad.push('double ' + a.t); }
      else if (d < L.gap - 0.001) bad.push(`gap ${d.toFixed(3)} at ${a.t}`);
      if (a.end && d > 0 && b.t < a.end + L.gap - 0.001 && (!L.chords || b.lane === a.lane || b.end)) bad.push('during a hold ' + b.t);
      if (a.end && d > 0 && b.t < a.end && n[j + 1] && n[j + 1].t === b.t) bad.push('double during a hold ' + b.t);
      if (d > 4) break;
    }
    if (together > 1) bad.push('three at once');
    if (n.filter(b => Math.abs(b.t - a.t) <= 2).length > 2 * L.perWindow) bad.push('too dense');
  }
  return bad.slice(0, 5);
}"""


@pytest.mark.parametrize('name,source,words', [('Midi', 'midi', '(drums)'), ('Tune', 'midi', '(melody)'),
                                              ('Lively', 'cue', 'beat map'), ('Bare', 'audio', 'listening')])
def test_charts_from_each_source(make, stub, name, source, words):
    p = make()
    p.open(name)
    page = p.page
    counts = []
    for level in ('easy', 'normal', 'hard'):
        first, again = page.evaluate(f"""async () => [await makeChart(app.song.data, '{level}'),
                                                       await makeChart(app.song.data, '{level}')]""")
        assert first == again and first['source'] == source and words in first['text'], first['text']
        assert first['lanes'] == (3 if level == 'easy' else 4)
        assert page.evaluate(f'c => ({CHECK})([c, LEVELS["{level}"]])', first) == []
        counts.append(len(first['notes']))
    print(f'\n  {name}: notes easy/normal/hard {counts}')
    assert 8 <= counts[0] < counts[1] <= counts[2]
    page.click('#levels [data-level="normal"]')
    page.wait_for_function("$('source-line').textContent.includes('notes')")
    assert words in page.inner_text('#source-line')
    if name == 'Bare':        # no sheet, no notes: the onsets must be the clicks
        notes = page.evaluate("app.song.charts.easy.notes.map(n => n.t)")
        off = max(abs(t - round(t * 2) / 2) for t in notes)
        print(f'  onsets against the clicks: worst {off * 1000:.1f} ms')
        assert off < 0.010
    if name == 'Lively':      # the quiet opening has fewer notes than the loud chorus
        notes = page.evaluate("app.song.charts.normal.notes.map(n => n.t)")
        quiet, loud = sum(2 <= t < 18 for t in notes), sum(42 <= t < 58 for t in notes)
        print(f'  16 s of quiet opening {quiet} notes, 16 s of chorus {loud}')
        assert quiet * 1.5 < loud
    assert p.errors == [] and stub.posts == []


def test_no_pile_of_candidates_can_break_the_limits(make, stub):
    page = make().page
    for level in ('easy', 'normal', 'hard'):
        bad = page.evaluate(f"""() => {{ let s = 7; const r = () => (s = (s * 48271) % 2147483647) / 2147483647;
          const out = [];
          for (let run = 0; run < 30; run++) {{
            const cands = Array.from({{length: 600}}, () => {{ const t = Math.round(r() * 1200) / 20;
              return {{t, w: r() * 4, lane: (r() * 4) | 0, end: r() < 0.2 ? t + r() * 3 : 0}}; }});
            const notes = unstick(tidy(cands, '{level}', 60), '{level}');
            out.push(...({CHECK})([{{notes}}, LEVELS['{level}']]));
          }}
          return out.slice(0, 6); }}""")
        assert bad == [], (level, bad)


# Random charts through the whole chain of each source, with times as a real song has them: many decimals.
RANDOM = """async ([source, level, runs]) => {
  let s = 11;
  const r = () => (s = (s * 48271) % 2147483647) / 2147483647;
  const out = { bad: 0, first: [], made: 0 };
  for (let run = 0; run < runs; run++) {
    const data = { name: `random-${run}`, duration: 60, midi: null, sheet: null, onsets: async () => [] };
    if (source === 'cue') {
      const beat = 0.3 + r() * 0.35, beats = [];
      for (let t = r(); t < 59; t += beat * (0.97 + r() * 0.06)) beats.push(t);
      data.sheet = { beats, downbeat: (r() * 4) | 0, energy: Array.from({ length: 120 }, () => (r() * 100) | 0),
        hits: Array.from({ length: 8 }, () => r() * 58).sort((a, b) => a - b),
        sections: [{ t0: 0, t1: 20, kind: 'intro' }, { t0: 20, t1: 40, kind: 'verse' }, { t0: 40, t1: 60, kind: 'hook' }] };
    } else {
      const times = Array.from({ length: 140 }, () => r() * 59);
      const notes = times.concat(times.filter(() => r() < 0.5));       // many sound at the very same moment
      if (source === 'midi') {
        const note = start => ({ start, pitch: 36 + ((r() * 40) | 0), velocity: r(), end: start + (r() < 0.3 ? r() * 3 : 0.1) });
        data.midi = [{ name: run % 2 ? 'Lead Vocal' : 'Drums', notes: notes.map(note) }, { name: 'Piano', notes: notes.slice(0, 90).map(note) }];
      } else data.onsets = async () => notes.map(t => ({ t, strength: r(), centre: r() * 200, held: r() < 0.3 ? r() * 3 : 0 }));
    }
    const chart = await makeChart(data, level);
    if (chart.source !== source) continue;
    out.made++;
    const bad = (CHECK)([chart, LEVELS[level]]);
    if (bad.length) { out.bad++; if (out.first.length < 3) out.first.push(`run ${run}: ${bad[0]}`); }
  }
  return out;
}"""


@pytest.mark.parametrize('source', ['cue', 'midi', 'audio'])
def test_random_charts_from_every_source_keep_the_limits(make, stub, source):
    page = make().page
    script = RANDOM.replace('(CHECK)', f'({CHECK})')
    for level in ('easy', 'normal', 'hard'):
        got = page.evaluate(script, [source, level, 150])
        print(f"\n  {source} {level}: {got['made']} random charts, {got['bad']} break a limit {got['first']}")
        assert got['made'] > 100 and got['bad'] == 0, got


@pytest.mark.parametrize('name,screen', [('phone', (390, 844)), ('landscape', (844, 390)), ('desktop', (1280, 800))])
def test_nothing_lies_over_a_note_on_its_way(make, stub, name, screen):
    p = make('desktop' if name == 'desktop' else 'phone')
    page = p.page
    page.set_viewport_size({'width': screen[0], 'height': screen[1]})
    ready(p, stub, name='Lively', level='hard')
    # every word, with the box it takes, and the order in which rings and notes are painted
    page.evaluate("""() => { window.words = []; window.order = [];
      const write = text, paint = put;
      text = (s, x, y, size, color, weight) => { write(s, x, y, size, color, weight);
        const w = ink.measureText(s).width; window.words.push([s, x - w / 2, y - size * 0.4, x + w / 2, y + size * 0.4]); };
      put = (s, x, y, scale) => { paint(s, x, y, scale);
        window.order.push(view.notes.includes(s) && Math.abs(y - view.line) > 2 ? 'note' : view.rings.includes(s) && scale > 1.15 ? 'ring' : '-'); };
      const d = draw; draw = (u, now) => { window.order.push('frame'); d(u, now); }; }""")
    page.wait_for_timeout(600)
    if os.environ.get('SHOTS'):
        page.screenshot(path=f"{os.environ['SHOTS']}/{name}-count.png")
    page.evaluate(ROBOT, 0)
    page.wait_for_function('game.combo >= 6 && game.word === "PERFECT" && performance.now() - game.wordAt < 120', timeout=60000)
    if os.environ.get('SHOTS'):
        page.screenshot(path=f"{os.environ['SHOTS']}/{name}-playing.png")
    page.wait_for_timeout(3000)
    bar, line, width = page.evaluate('[view.bar, view.line, view.W]')
    words = page.evaluate('window.words')
    said = {w[0] for w in words}
    assert 'PERFECT' in said and 'Tap when a shape reaches the line' in said and any(w.endswith(' in a row') for w in said)
    # no two different words take the same place in one frame
    frames_of_words = page.evaluate("""() => { const out = []; let now = [];
      for (const w of window.words) { if (now.some(o => o[0] === w[0])) { out.push(now); now = []; } now.push(w); }
      return out; }""")
    clash = [(a[0], b[0]) for f in frames_of_words for i, a in enumerate(f) for b in f[i + 1:]
             if a[1] < b[3] and b[1] < a[3] and a[2] < b[4] - 1 and b[2] < a[4] - 1
             and ('Tap when' in a[0] + b[0]) == (a[0].isdigit() and len(a[0]) == 1 or b[0].isdigit() and len(b[0]) == 1)]
    assert not clash, clash[:3]
    over = [w for w in words if w[4] > bar + 1 and w[2] < line]
    assert not over, f'over the notes (bar ends {bar:.0f}, line {line:.0f}): {over[:4]}'
    assert all(w[1] >= 0 and w[3] <= width for w in words)
    # words in the bar do not run into each other or the pause button
    button = page.evaluate("(() => { const r = $('pause-btn').getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })()")
    crowd = [w for w in words if w[1] < button[2] and w[3] > button[0] and w[2] < button[3] and w[4] > button[1]]
    assert not crowd, crowd[:3]
    score = [w for w in words if w[0].isdigit() and abs((w[1] + w[3]) / 2 - width / 2) < 2]
    right = [w for w in words if w[0] in ('PERFECT', 'GOOD', 'MISS') or w[0].endswith(' in a row')]
    assert max(w[3] for w in score) <= min(w[1] for w in right)
    painted = ' '.join(page.evaluate('window.order')).split('frame')
    assert any('ring' in f for f in painted)
    assert not [f for f in painted if 'note' in f and 'ring' in f[f.index('note'):]], 'a ring painted over a note'
    assert p.errors == []


def test_songs_that_cannot_be_played_say_so(make, stub):
    p = make('phone')
    page = p.page
    p.open('Silent')
    assert page.inner_text('#start') == 'No rhythm found' and page.is_disabled('#start')
    p.open('Broken')
    assert page.inner_text('#start') == 'Cannot play this song' and 'could not be played' in page.inner_text('#source-line')
    p.shot('broken')
    page.click('#setup-back')
    page.click('#tab-library')
    page.click('.track:has-text("Library")')
    page.wait_for_function("!$('start').disabled", timeout=30000)
    assert 'listening' in page.inner_text('#source-line') and not page.is_visible('#extras')
    assert stub.posts == []
    assert [e for e in p.errors if 'Failed to load resource' not in e] == []


def test_nothing_is_ordered_without_a_click_on_a_price(make, stub):
    p = make('phone')
    page = p.page
    stub.stems = set()
    p.open('Clicks')
    assert page.inner_text('#buy-stems') == 'Get the separate voice: 10 credits' and not page.is_visible('#buy-midi')
    page.evaluate("$('buy-stems').click()")            # a click made by a script is not the person's
    page.click('#start')
    page.wait_for_timeout(3000)
    page.click('#pause-btn')
    page.click('#finish')
    page.click('#res-songs')
    assert stub.posts == []
    p.open('Clicks')
    page.evaluate('SongKit.options.pollMs = 100')
    page.dblclick('#buy-stems')
    page.wait_for_function('app.song.stems.length === 2', timeout=20000)
    assert stub.posts.count('stem_separate') == 1
    assert page.inner_text('#buy-midi') == 'Get note data for a closer chart: free'
    assert 'midi' not in stub.posts
    page.click('#buy-midi')
    page.wait_for_function("app.song.data.midi", timeout=20000)
    assert stub.posts.count('midi') == 1


SMALL = """() => [...document.querySelectorAll('button, input, select')]
  .filter(e => { const r = e.getBoundingClientRect(); return r.width && r.height; })
  .map(e => { const r = e.getBoundingClientRect(); return [e.id || e.className, Math.round(r.width), Math.round(r.height)]; })
  .filter(([, w, h]) => w < 44 || h < 44)"""


@pytest.mark.parametrize('size', SIZES)
def test_a_person_plays_by_touch_or_keys_and_sees_a_result(make, stub, size):
    p = make(size)
    page = p.page
    assert page.evaluate(SMALL) == []
    p.shot('songs')
    p.open('Lively', 'hard' if size == 'desktop' else 'normal')
    assert page.evaluate(SMALL) == []
    p.shot('setup')
    if size == 'phone':
        page.context.new_cdp_session(page).send('Emulation.setCPUThrottlingRate', {'rate': 4})
    page.click('#start')
    page.wait_for_timeout(700)
    p.shot('count-in')
    # one step: a frame between the jump and the skip would count every passed note as missed
    page.evaluate('() => { game.first = game.notes.findIndex(n => n.t > 41.5); player.seek(41); }')
    hits = 0
    for _ in range(40):                                  # real taps and keys on whatever is due
        lane = page.evaluate("""() => new Promise(done => { const tick = () => {
          const u = clockNow(), n = game.notes.slice(game.first).find(x => x.state === 0 && x.t > u - 0.02);
          if (n && n.t - u < 0.015) done(n.lane); else setTimeout(tick, 4); }; tick(); })""")
        if size == 'phone':
            at = page.evaluate(f'[view.x + view.lane * ({lane} + 0.5), view.line]')
            page.touchscreen.tap(*at)
        else:
            page.keyboard.press(['d', 'f', 'j', 'k'][lane])
        hits += 1
        if hits == 20:
            p.shot('in-play')
    score = page.evaluate(SCORE)
    times = sorted(page.evaluate('frames'))
    mean, p95 = sum(times) / len(times), times[int(len(times) * 0.95)]
    print(f'\n  {size}{" (CPU 4x slower)" if size == "phone" else ""}: {hits} taps -> {score}; drawing per frame '
          f'mean {mean:.2f} ms, 95th {p95:.2f} ms, worst {times[-1]:.2f} ms over {len(times)} frames')
    assert score['perfect'] + score['good'] >= 25
    assert p95 < 8
    page.click('#pause-btn')
    assert page.evaluate(SMALL) == []
    p.shot('paused')
    page.click('#finish')
    assert page.is_visible('#scr-result') and int(page.inner_text('#res-score')) > 2000
    assert page.evaluate(SMALL) == []
    p.shot('result')
    assert p.errors == []


def test_a_whole_song_keeps_the_best_score(make, stub):
    p = make()
    ready(p, stub, level='easy')
    page = p.page
    page.evaluate(ROBOT, 0)
    page.wait_for_timeout(4000)
    page.evaluate('() => { game.notes = game.notes.filter(n => n.t < 6); game.lastEnd = 6; }')
    page.wait_for_selector('#scr-result', state='visible', timeout=15000)
    assert page.inner_text('#stars') == '' and page.get_attribute('#stars', 'aria-label') == '3 of 3 stars'
    page.wait_for_function("$('res-line').textContent.includes('New best')")
    assert [v[1] for v in stub.stored()['best']['clicks.mp3|easy'].values()] == [3]
    page.click('#res-songs')
    assert 'easy 3 of 3 stars' in page.inner_text('.track:has-text("Clicks")')
    assert p.errors == []


# ── what is kept must never be lost ─────────────────────────────────────────

OLD = {'delay': {'1000': [0.19, True]},
       'best': {'clicks.mp3|easy': {'99999': [100, 3]}, 'midi.mp3|hard': {'1200': [80, 2]}}}


def put_old(stub, text=None):
    folder = canvas._CANVAS_DATA_DIR / 'beatgame'
    folder.mkdir(parents=True, exist_ok=True)
    return folder, text if text is not None else json.dumps(OLD)


def seed(stub, p, text=None):
    """The file of this very device, written while no page reads it."""
    name = p.page.evaluate('keptPath').split('?')[0].rsplit('/', 1)[1]
    folder, text = put_old(stub, text)
    (folder / name).write_text(text)
    return folder / name


def short_song(p, name='Lively'):
    """Play a few notes of a song to its end."""
    ready(p, p.stub, name=name, level='easy')
    p.page.evaluate(ROBOT, 0)
    p.page.wait_for_function('game.perfect >= 2', timeout=15000)
    p.page.evaluate('() => { game.notes = game.notes.filter(n => n.t < 5); game.lastEnd = 5; }')
    p.page.wait_for_selector('#scr-result', state='visible', timeout=15000)


def again(p):
    p.page.reload()
    p.page.wait_for_selector('.track')


@pytest.mark.parametrize('failures', [1, 2, 1000], ids=['once', 'at-load-and-at-save', 'for-good'])
def test_a_read_that_fails_never_costs_the_old_scores(make, stub, failures):
    p = make()
    p.stub = stub
    path = seed(stub, p)
    stub.fail = failures
    again(p)                          # the first read fails
    short_song(p)
    page = p.page
    page.wait_for_function("/New best|could not be saved/.test($('res-line').textContent)", timeout=10000)
    stored = json.loads(path.read_text())
    assert stored['best']['clicks.mp3|easy'] == {'99999': [100, 3]} and stored['best']['midi.mp3|hard']
    assert delay(stored) == 0.19
    if failures == 1000:
        assert 'could not be saved' in page.inner_text('#res-line') and stored == OLD
        stub.fail = 0                 # the server is back: it is tried again, quietly
    page.wait_for_function("kept.scores['lively.mp3|easy'] && kept.scores['clicks.mp3|easy']", timeout=70000)
    stored = json.loads(path.read_text())
    assert stored['best']['lively.mp3|easy'] and stored['best']['clicks.mp3|easy'] == {'99999': [100, 3]}
    assert delay(stored) == 0.19 and page.evaluate('kept.offset') == 0.19
    assert [e for e in p.errors if 'Failed to load resource' not in e] == []


@pytest.mark.parametrize('damaged', ['{"best": {', '', '[1, 2]'], ids=['cut-off', 'empty', 'a-list'])
def test_a_damaged_file_is_left_as_it_is(make, stub, damaged):
    p = make()
    p.stub = stub
    path = seed(stub, p, damaged)
    again(p)
    short_song(p)
    p.page.wait_for_function("$('res-line').textContent.includes('could not be saved')", timeout=10000)
    p.page.click('#res-songs')
    p.page.click('#open-timing')
    p.page.click('#scr-timing .delay-more')
    p.page.wait_for_timeout(1500)
    assert path.read_text() == damaged


def test_no_file_starts_empty(make, stub):
    p = make()
    p.stub = stub
    short_song(p)
    p.page.wait_for_function("$('res-line').textContent.includes('New best')")
    assert list(stub.stored()['best']) == ['lively.mp3|easy'] and 'delay' not in stub.stored()


def test_two_tabs_do_not_undo_each_other(make, stub):
    one, two = make(), make()
    one.stub = two.stub = stub
    # two has been open all along, and knows nothing of what one does
    one.page.click('#open-timing')
    for _ in range(3):
        one.page.click('#scr-timing .delay-more')
    one.page.click('#timing-done')
    one.page.wait_for_timeout(800)
    short_song(one, 'Clicks')
    one.page.wait_for_function("$('res-line').textContent.includes('New best')")
    short_song(two, 'Lively')
    two.page.wait_for_function("$('res-line').textContent.includes('New best')")
    stored = stub.stored()
    assert set(stored['best']) == {'clicks.mp3|easy', 'lively.mp3|easy'}
    assert delay(stored) == 0.03, 'a finished song does not write the delay'
    assert two.page.evaluate('kept.offset') == 0.03 and two.page.evaluate("!!kept.scores['clicks.mp3|easy']")
    # the same song in both: the higher score stays, whoever writes last
    for tab, score in ((one, 5000), (two, 700)):
        tab.page.evaluate(f"async () => {{ unsent.best = {{'bare.mp3|hard': {{'{score}': [90, 2]}}}}; await sync(); }}")
    one.page.evaluate('sync()')
    assert one.page.evaluate("kept.scores['bare.mp3|hard'].score") == 5000


def test_the_delay_last_set_by_a_person_wins(make, stub):
    one, two = make(), make()
    for tab, clicks in ((one, 5), (two, 2)):
        tab.page.click('#open-timing')
        for _ in range(clicks):
            tab.page.click('#scr-timing .delay-more')
        tab.page.wait_for_timeout(800)
    assert delay(stub.stored()) == 0.02
    # a change that waited for a server that was away does not beat a later one
    stub.fail = 1000
    one.page.click('#scr-timing .delay-more')
    one.page.wait_for_timeout(800)
    stub.fail = 0
    two.page.click('#scr-timing .delay-more')
    two.page.wait_for_timeout(800)
    one.page.evaluate('sync()')
    assert delay(stub.stored()) == 0.03 and one.page.evaluate('kept.offset') == 0.03

NUDGE = "document.querySelector('#scr-timing .delay-less').click()"
LEAVE = """() => { Object.defineProperty(document, 'hidden', {get: () => true, configurable: true});
  document.dispatchEvent(new Event('visibilitychange')); }"""


@pytest.mark.parametrize('how', ['read-is-slow', 'read-failed'])
def test_a_step_taken_before_the_first_read_is_kept_and_costs_nothing(make, stub, how):
    p = make()
    path = seed(stub, p)
    if how == 'read-is-slow':
        stub.slow = [2.0]
    else:
        stub.fail = 1
    again(p)
    p.page.click('#open-timing')
    p.page.evaluate(NUDGE)
    p.page.wait_for_function('!unsent.delay && kept.offset === 0.18', timeout=15000)
    stored = json.loads(path.read_text())
    assert delay(stored) == 0.18, 'ten less than what was stored'
    assert stored['best'] == OLD['best']


def test_a_change_made_just_before_leaving_is_saved(make, stub):
    p = make()
    p.page.click('#open-timing')
    p.page.wait_for_function('readOk')
    p.page.evaluate("document.querySelector('#scr-timing .delay-more').click()")
    p.page.goto('about:blank')                     # well inside the 300 ms wait
    for _ in range(40):
        if stub.stored().get('delay'):
            break
        time.sleep(0.1)
    assert delay(stub.stored()) == 0.01


def test_nothing_is_sent_on_leaving_before_a_read_has_worked(make, stub):
    p = make()
    path = seed(stub, p)
    stub.fail = 1000
    again(p)
    p.page.click('#open-timing')
    stub.bodies.clear()
    p.page.evaluate(NUDGE)
    p.page.goto('about:blank')
    time.sleep(1)
    assert all(b == {} for b in stub.bodies), stub.bodies
    assert json.loads(path.read_text()) == OLD


def test_saves_that_overtake_each_other_and_saves_that_fail(make, stub):
    p = make()
    page = p.page
    page.click('#open-timing')
    page.wait_for_function('readOk')
    stub.slow = [0, 1.5]                           # the write of the first change is held up ...
    page.evaluate("document.querySelector('#scr-timing .delay-more').click()")
    page.wait_for_timeout(600)
    page.evaluate("document.querySelector('#scr-timing .delay-more').click()")
    page.evaluate(LEAVE)                           # ... and the second goes out past it
    page.wait_for_timeout(2500)
    assert delay(stub.stored()) == 0.02
    stub.fail_writes = 1
    page.evaluate("Object.defineProperty(document, 'hidden', {get: () => false, configurable: true})")
    page.evaluate("document.querySelector('#scr-timing .delay-more').click()")
    page.wait_for_timeout(600)
    assert delay(stub.stored()) == 0.02, 'that write failed'
    page.evaluate("chooseLevel('hard')")          # the next save takes it along
    page.wait_for_timeout(900)
    stored = stub.stored()
    assert delay(stored) == 0.03 and 'hard' in stored['level'].values()


def test_leaving_stops_the_timing_test(make, stub):
    p = make('phone')
    page = p.page
    page.click('#open-timing')
    page.evaluate("""() => { window.stopped = 0; const real = OscillatorNode.prototype.stop;
      OscillatorNode.prototype.stop = function (t) { if (t === undefined) window.stopped++; return real.call(this, t); }; }""")
    page.click('#timing-start')
    page.wait_for_timeout(1500)
    page.evaluate("for (let i = 0; i < 9; i++) tapAlong(performance.now())")      # enough taps for a result
    page.evaluate(LEAVE)
    assert page.evaluate('tapTest.clicks.length') == 0 and page.evaluate('window.stopped') == 12
    assert page.is_enabled('#timing-start') and 'Stopped' in page.inner_text('#timing-note')
    page.wait_for_timeout(9500)                    # past the end of the test that was running
    assert 'Stopped' in page.inner_text('#timing-note') and page.evaluate('kept.offset') == 0
    assert 'delay' not in stub.stored() and p.errors == []


# how many drawing loops are waiting for their next frame
LOOPS = """(() => { const ask = window.requestAnimationFrame.bind(window), drop = window.cancelAnimationFrame.bind(window);
  window.loops = new Set();
  window.requestAnimationFrame = fn => { const id = ask(now => { window.loops.delete(id); fn(now); });
    if (fn.name === 'frame') window.loops.add(id); return id; };
  window.cancelAnimationFrame = id => { window.loops.delete(id); drop(id); }; })()"""


def test_one_drawing_loop_while_a_game_is_on_and_none_otherwise(make, stub):
    p = make()
    page = p.page
    page.add_init_script(LOOPS)
    again(p)

    def loops(want, when):
        page.wait_for_timeout(250)
        got = [page.evaluate('window.loops.size') for _ in range(3)]
        assert got == [want] * 3, (when, got)

    loops(0, 'on the list')
    p.open('Lively', 'easy')
    loops(0, 'on the song screen')
    page.click('#start')
    loops(1, 'playing')
    for _ in range(2):
        page.click('#pause-btn')
        loops(0, 'paused')
        page.click('#resume')
        loops(1, 'resumed')
    page.click('#pause-btn')
    page.click('#restart')
    loops(1, 'started again')
    page.click('#pause-btn')
    page.click('#finish')
    loops(0, 'on the result')
    page.click('#again')
    loops(1, 'play again')
    page.click('#pause-btn')
    page.click('#quit')
    loops(0, 'back on the list')
    p.open('Clicks', 'easy')
    page.click('#start')
    loops(1, 'another song')
    assert p.errors == []

PARTS = "[...document.querySelectorAll('#repeat option')].map(o => o.value).filter(Boolean)"
EMPTY_PARTS = """level => [...document.querySelectorAll('#repeat option')].filter(o => o.value).map(o => {
  const [a, b] = o.value.split(',').map(Number);
  return [o.textContent, app.song.charts[level].notes.filter(n => n.t >= a && n.t < b - 0.05).length];
}).filter(([, count]) => count < 4)"""


def test_only_parts_with_notes_can_be_repeated(make, stub):
    p = make()
    page = p.page
    p.open('Sparse', 'hard')
    hard = page.evaluate(PARTS)
    assert page.evaluate(EMPTY_PARTS, 'hard') == []
    assert '4.4,14' in hard and '1.2,4.4' not in hard
    page.select_option('#repeat', '4.4,14')
    page.click('#levels [data-level="easy"]')          # two notes are left in that part
    page.wait_for_function("app.song.charts.easy && !$('start').disabled")
    assert page.evaluate(EMPTY_PARTS, 'easy') == [] and '4.4,14' not in page.evaluate(PARTS)
    assert page.input_value('#repeat') == '' and 'whole song' in page.inner_text('#repeat-note')
    page.click('#start')
    page.wait_for_function('app.screen === "play"')
    assert page.evaluate('game.loop') is None and p.errors == []


def test_every_part_offered_for_random_charts_has_notes(make, stub):
    page = make().page
    for source in ('cue', 'midi', 'audio'):
        got = page.evaluate("""async source => {
          let s = 5; const r = () => (s = (s * 48271) % 2147483647) / 2147483647;
          let offered = 0, left = 0, bad = 0;
          for (let run = 0; run < 100; run++) {
            const thin = r();
            const times = Array.from({ length: 8 + (r() * 60 | 0) }, () => r() * 59 * (r() < 0.3 ? thin : 1));
            const cuts = [0, r() * 60, r() * 60, r() * 60, 60].sort((a, b) => a - b);
            const sections = cuts.slice(1).map((t1, i) => ({ t0: cuts[i], t1, kind: 'verse' }));
            const data = { name: `p${run}`, duration: 60, midi: null, sheet: { beats: [], sections }, onsets: async () =>
              times.map(t => ({ t, strength: r(), centre: r(), held: 0 })) };
            if (source === 'midi') data.midi = [{ name: 'Drums', notes: times.map(start => ({ start, pitch: 36, velocity: r() })) }];
            if (source === 'cue') data.sheet = { beats: Array.from({ length: 59 }, (_, i) => i + r() * 0.1), downbeat: 0,
              energy: Array.from({ length: 120 }, () => r() * 40 | 0), sections, hits: [] };
            const chart = await makeChart(data, ['easy', 'normal', 'hard'][run % 3]);
            const parts = partsFor(data.sheet, 60, chart.notes);
            offered += parts.length; left += sections.length - parts.length;
            bad += parts.filter(p => chart.notes.filter(n => n.t >= p.a && n.t < p.b - 0.05).length < 4).length;
          }
          return { offered, left, bad };
        }""", source)
        print(f'\n  {source}: {got}')
        assert got['offered'] > 50 and got['left'] > 20 and got['bad'] == 0, got


HOLDS = """level => { app.song.charts[level] = { level, lanes: 4, source: 'cue', text: 'holds',
  notes: Array.from({ length: 8 }, (_, i) => ({ t: 2 + i, lane: i % 4, end: 2.6 + i, stem: 'vocal' })) }; renderSetup(); }"""


@pytest.mark.parametrize('how', ['held', 'left-alone', 'let-go', 'paused-while-holding'])
def test_a_note_counts_once_however_it_is_played(make, stub, how):
    p = make()
    p.open('Clicks', 'normal')
    page = p.page
    page.evaluate(EARS)
    page.evaluate(HOLDS, 'normal')
    page.click('#start')
    page.wait_for_function('app.screen === "play" && game')
    if how == 'held':
        page.evaluate(ROBOT, 0)
    elif how != 'left-alone':
        page.evaluate(ROBOT, 0)
        page.evaluate('() => { window.real = release; }')
        if how == 'let-go':                  # every finger comes up straight after the hit
            page.evaluate('() => { const real = press; press = (lane, stamp) => { real(lane, stamp); setTimeout(() => release(lane), 60); }; }')
        else:
            page.wait_for_function('game.held.size === 1', timeout=15000)
            page.click('#pause-btn')
            page.click('#resume')
    page.wait_for_selector('#scr-result', state='visible', timeout=30000)
    perfect, good, miss = (int(page.inner_text(f'#res-{k}')) for k in ('perfect', 'good', 'miss'))
    percent = int(page.inner_text('#res-line').split('%')[0])
    print(f'\n  eight held notes, {how}: {perfect} + {good} + {miss}, {percent}%')
    assert perfect + good + miss == 8, 'as many as the chart has'
    if how == 'held' or how == 'paused-while-holding':
        assert perfect == 8 and percent == 100
    else:
        assert miss == 8 and percent == 0
    assert p.errors == []

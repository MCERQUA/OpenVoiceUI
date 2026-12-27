"""The DJ booth page in a real headless Chromium, against a stand-in for /api/suno.

The songs are clicks made with ffmpeg (120 and 126 BPM), so where the beats of each deck really are can be
heard and measured on the audio thread. Skipped without playwright, a browser or ffmpeg.
BOOTH=<file> serves another dj-booth.html (to see these tests fail); SHOTS=<dir> keeps the screenshots.
"""
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, Response, jsonify, request, send_file  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; worker-src 'self' blob:")
# name: (title, tempo, seconds)
SONGS = {'one': ('Morning Drive', 120, 90), 'two': ('City Lights', 126, 90), 'short': ('Quick Start', 120, 36),
         'next': ('Second Wind', 122, 36), 'last': ('Home Run', 118, 36)}
RECORDER = """
registerProcessor('tap', class extends AudioWorkletProcessor {
  constructor() { super(); this.last = [-1e9, -1e9, -1e9]; this.peak = 0; this.n = 0; }
  process(inputs, outputs) {
    (inputs[0] || []).forEach((data, ch) => data.forEach((v, i) => {
      const a = Math.abs(v);
      if (ch === 2) this.peak = Math.max(this.peak, a);
      if (a > (ch === 2 ? 0.08 : 0.15)) {
        if (currentFrame + i - this.last[ch] > sampleRate * 0.2) this.port.postMessage([ch, (currentFrame + i) / sampleRate]);
        this.last[ch] = currentFrame + i;
      }
    }));
    outputs[0].forEach(o => o.fill(1e-6));      // Chromium slows a clock whose output stays silent
    if (++this.n % 32 === 0) this.port.postMessage([3, this.peak]);
    return true;
  }
});
registerProcessor('level', class extends AudioWorkletProcessor {
  constructor() { super(); this.sum = [0, 0]; this.n = 0; }
  process(inputs, outputs) {
    for (let ch = 0; ch < 2; ch++) { const d = inputs[0] && inputs[0][ch]; if (d) for (const v of d) this.sum[ch] += v * v; }
    outputs[0].forEach(o => o.fill(1e-6));
    this.n += 128;
    if (this.n >= 960) { this.port.postMessage(this.sum.map(x => Math.sqrt(x / this.n))); this.sum = [0, 0]; this.n = 0; }
    return true;
  }
});
"""
# what goes into a deck, both sides, in pieces of 20 ms
LEVELS = """async deck => {
  const c = booth.ctx, into = booth.decks[deck].player.output;
  if (!window.levelReady) { window.levelReady = c.audioWorklet.addModule('/tap.js'); }
  await window.levelReady;
  const node = new AudioWorkletNode(c, 'level', { channelCount: 2, channelCountMode: 'explicit', outputChannelCount: [1] });
  into.connect(node); node.connect(c.destination);
  window.levels = window.levels || {};
  levels[deck] = [];
  node.port.onmessage = e => levels[deck].push(e.data);
}"""
# channel 0: deck A, 1: deck B (both after their faders), 2: what leaves the page
TAP = """async () => {
  const c = booth.ctx;
  await (window.levelReady = window.levelReady || c.audioWorklet.addModule('/tap.js'));
  const tap = new AudioWorkletNode(c, 'tap', { channelCount: 3, channelCountMode: 'explicit', channelInterpretation: 'discrete', outputChannelCount: [1] });
  const merge = c.createChannelMerger(3);
  booth.decks.A.xf.connect(merge, 0, 0); booth.decks.B.xf.connect(merge, 0, 1); booth.out.connect(merge, 0, 2);
  merge.connect(tap); tap.connect(c.destination);
  window.heard = { clicks: [[], [], []], peak: 0 };
  tap.port.onmessage = e => { if (e.data[0] === 3) heard.peak = e.data[1]; else heard.clicks[e.data[0]].push(e.data[1]); };
}"""


def sheet(bpm, seconds):
    step = 60 / bpm
    beats = [round(k * step, 5) for k in range(1, int((seconds - 0.1) / step))]
    bar = 4 * step
    mark = lambda bars: round(step + bars * bar, 3)
    total = int((beats[-1] - beats[0]) / bar)
    return {'v': 1, 'bpm': bpm, 'downbeat': 0, 'beats': beats, 'sections': [
        {'t0': 0, 't1': mark(2), 'kind': 'intro'}, {'t0': mark(2), 't1': mark(6), 'kind': 'verse'},
        {'t0': mark(6), 't1': mark(total - 5), 'kind': 'hook'}, {'t0': mark(total - 5), 't1': seconds, 'kind': 'outro'}]}


def ffmpeg(path, left, right, seconds):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f"aevalsrc='{left}|{right}':s=48000:d={seconds}",
                    str(path)], check=True)


def both_and_stems(folder, name, expr, seconds):
    """The song, and its stems: the voice is the left side, the music the right, so each can be heard apart."""
    ffmpeg(folder / f'{name}.wav', expr, expr, seconds)
    ffmpeg(folder / f'{name}-vocal.wav', expr, '0', seconds)
    ffmpeg(folder / f'{name}-instrumental.wav', '0', expr, seconds)


def click(bpm):
    step = 60 / bpm
    return f'0.8*sin(2*PI*1000*t)*gte(t,{step - 0.005})*lt(mod(t+0.0000001,{step}),0.01)'


class Stub:
    def __init__(self, folder):
        self.folder, self.posts, self.stems, self.polls, self.stops = folder, [], set(), 0, 0
        for name, (_, bpm, seconds) in SONGS.items():
            both_and_stems(folder, name, click(bpm), seconds)
        both_and_stems(folder, 'hum', '0.5*sin(2*PI*440*t)', 40)
        ffmpeg(folder / 'bare.wav', click(100), click(100), 30)
        ffmpeg(folder / 'loud.wav', '0.99*sin(2*PI*90*t)', '0.99*sin(2*PI*90*t)', 20)
        (folder / 'broken.wav').write_bytes(b'this is not a song' * 100)
        self.reset()

    def reset(self):
        self.posts.clear()
        self.polls, self.stops = 0, 0
        self.stems = {'one.wav'}
        self.slow, self.stems_gone = 0, False      # songs whose kit takes long; stem files that do not arrive
        self.kit_delay, self.kits_go = (0, None), None        # (seconds, but not for this song), ended early by the event
        for gate in getattr(self, 'gates', {}).values():
            gate.set()
        self.gates, self.spoiled = {}, set()       # song files held back until the gate is set; files that are no song

    def kit(self, name):
        stem = name[:-4]
        if stem in SONGS:
            title, bpm, seconds = SONGS[stem]
            cue = {'url': '/x', 'sheet': sheet(bpm, seconds)}
        else:
            title, bpm, seconds, cue = stem.title(), None, 20, None
        stems = {p: f'/stems/{stem}-{p}.wav' for p in ('vocal', 'instrumental')} if name in self.stems else {}
        missing = [] if stems else [{'part': 'stems', 'action': 'stem_separate', 'note': 'paid: 10 credits vocal + instrumental, 50 all stems'}]
        return {'action': 'song_kit', 'filename': name, 'title': title, 'file': {'url': '/generated_music/' + name, 'duration': seconds},
                'bpm': bpm, 'cue': cue, 'lyrics': None, 'stems': stems, 'midi': [], 'cover_images': [], 'missing': missing}

    def app(self):
        app = Flask(__name__)
        songs = [{'filename': f'{n}.wav', 'title': t, 'url': f'/generated_music/{n}.wav', 'duration_seconds': s}
                 for n, (t, _, s) in SONGS.items()]
        songs.append({'filename': 'loud.wav', 'title': 'Loud', 'url': '/generated_music/loud.wav', 'duration_seconds': 20})
        songs.append({'filename': 'hum.wav', 'title': 'Long Note', 'url': '/generated_music/hum.wav', 'duration_seconds': 40})
        slow = lambda: [{'filename': f'slow{i}.wav', 'title': f'Slow {i}', 'url': '/generated_music/bare.wav'} for i in range(self.slow)]

        @app.after_request
        def csp(resp):
            resp.headers['Content-Security-Policy'] = CSP
            return resp

        @app.route('/pages/dj-booth.html')
        def page():
            return Response(Path(os.environ.get('BOOTH') or ROOT / 'default-pages' / 'dj-booth.html').read_text(), mimetype='text/html')

        @app.route('/tap.js')
        def tap():
            return Response(RECORDER, mimetype='text/javascript')

        @app.route('/pages/_shared/song-kit.js')
        def kit_js():
            return send_file(ROOT / 'canvas-shared' / 'song-kit.js', mimetype='text/javascript')

        @app.route('/generated_music/<name>')
        @app.route('/music/<name>')
        @app.route('/stems/<name>')
        def song(name):
            if name in self.gates:
                self.gates[name].wait(60)
            if name in self.spoiled:
                return Response(b'this is not a song' * 100, mimetype='audio/wav')
            if self.stems_gone and request.path.startswith('/stems/'):
                return Response('gone', status=404)
            return send_file(self.folder / name, conditional=True)

        @app.route('/api/music')
        def music():
            if request.args.get('action') == 'stop':
                self.stops += 1
                return jsonify(action='stop')
            return jsonify(tracks=[{'filename': f'{n}.wav', 'title': t, 'url_prefix': '/music/'}
                                   for n, t in (('bare', 'Old Tape'), ('broken', 'Bad File'))])

        @app.route('/api/suno', methods=['GET', 'POST'])
        def suno():
            body = request.get_json(silent=True) or {}
            action = body.get('action') or request.args.get('action')
            if action == 'list':
                return jsonify(songs=slow() + songs)
            if action == 'song_kit':
                if request.args['filename'].startswith('slow'):
                    time.sleep(4)
                delay, but = self.kit_delay
                if delay and request.args['filename'] != but:
                    self.kits_go.wait(delay)
                return jsonify(self.kit(request.args['filename']))
            self.posts.append(action)
            if action == 'stem_separate':
                return jsonify(action='generating', task_id='t1')
            if action == 'stem_result':
                self.polls += 1
                if self.polls < 2:
                    return jsonify(action='generating', task_id='t1')
                self.stems.add(body['filename'])
                return jsonify(action='complete')
            return jsonify(action='error', response='not in the stand-in')

        return app


@pytest.fixture(scope='module')
def stand_in(tmp_path_factory):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg not installed')
    stub = Stub(tmp_path_factory.mktemp('songs'))
    server = make_server('127.0.0.1', 0, stub.app(), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stub.url = f'http://127.0.0.1:{server.server_port}'
    yield stub
    server.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(args=['--mute-audio', '--autoplay-policy=no-user-gesture-required'])
        except Exception as exc:
            pytest.skip(f'no browser: {exc}')
        yield b
        b.close()


@pytest.fixture
def stub(stand_in):
    stand_in.reset()
    return stand_in


SIZES = {'phone': dict(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True),
         'landscape': dict(viewport={'width': 844, 'height': 390}, is_mobile=True, has_touch=True),
         'small-landscape': dict(viewport={'width': 667, 'height': 375}, is_mobile=True, has_touch=True),
         'desktop': dict(viewport={'width': 1280, 'height': 800})}


class Booth:
    def __init__(self, browser, stub, size='desktop', tap=False, listed=True):
        self.context = browser.new_context(**SIZES[size])
        self.page = self.context.new_page()
        self.errors, self.size = [], size
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.on('console', lambda m: m.type == 'error' and 'broken' not in m.text and self.errors.append(m.text))
        self.page.goto(stub.url + '/pages/dj-booth.html')
        self.page.wait_for_function('booth.tracks.length > 5')
        if listed:
            self.page.evaluate('booth.kitsRead')
        if tap:
            self.page.evaluate(TAP)

    def js(self, code, arg=None):
        return self.page.evaluate(code, arg)

    def load(self, deck, title):
        """Through the song list, as a person does it."""
        self.page.click('#songs')
        self.page.click(f'button[aria-label="Load {title} to deck {deck}"]')
        self.page.wait_for_function(f"!booth.decks.{deck}.loading && !!booth.decks.{deck}.kit | !!booth.decks.{deck}.peaks")
        self.page.wait_for_function(f'!booth.decks.{deck}.loading && !!booth.decks.{deck}.peaks')

    def tab(self, deck, name):
        if self.page.is_visible(f'#deck-{deck} [data-tab="{name}"]'):
            self.page.click(f'#deck-{deck} [data-tab="{name}"]')

    def press(self, deck, button):
        self.page.click(f'#deck-{deck} .{button}')

    def tempo(self, deck, value):
        self.tab(deck, 'tempo')
        self.page.fill(f'#deck-{deck} .p-tempo input', str(value))

    def wait(self, seconds):
        self.page.wait_for_timeout(int(seconds * 1000))

    def heard(self):
        return self.js('heard')

    def shot(self, name):
        if os.environ.get('SHOTS'):
            self.page.screenshot(path=f"{os.environ['SHOTS']}/{self.size}-{name}.png")

    def close(self):
        assert self.errors == []
        self.context.close()


def offsets(a, b, start, end, quiet=()):
    """For every click of deck A between start and end: how far the nearest click of deck B is."""
    out = []
    for t in a:
        if start <= t <= end and not any(q - 0.1 <= t <= q + 0.15 for q in quiet):
            out.append((min(abs(t - x) for x in b), t))
    return out


# ── beat sync ───────────────────────────────────────────────────────────────

def test_synced_decks_stay_together_for_a_minute(browser, stub):
    s = Booth(browser, stub, tap=True)
    s.load('A', 'Morning Drive')
    s.load('B', 'City Lights')
    s.press('A', 'play')
    s.wait(1.3)
    s.press('B', 'sync')
    assert abs(s.js('booth.decks.B.player.rate') - 120 / 126) < 1e-4
    s.press('B', 'play')
    s.wait(0.6)
    now = lambda: s.js('booth.ctx.currentTime')
    began, edges, marks = now(), [], {}

    def do(label, seconds, action):
        s.wait(seconds)
        edges.append(now())
        action()
        marks[label] = edges[-1]

    def loop(deck, n):
        s.tab(deck, 'loops')
        s.page.click(f'#deck-{deck} button[aria-label="Loop {n} beats"]')

    def part(deck, kind):
        s.tab(deck, 'cues')
        s.page.click(f'#deck-{deck} .p-cues button:has-text("{kind}")')

    do('loop on B', 5, lambda: loop('B', 4))
    do('loop off', 5, lambda: loop('B', 4))
    do('A to the hook', 4, lambda: part('A', 'hook'))
    do('B ahead 4', 4, lambda: (s.tab('B', 'loops'), s.page.click('#deck-B button:has-text("Ahead 4")')))
    do('A faster 4%', 4, lambda: s.tempo('A', 4))
    do('A slower 3%', 8, lambda: s.tempo('A', -3))
    do('loop on A', 6, lambda: loop('A', 8))
    do('loop off A', 6, lambda: loop('A', 8))
    do('tap B overview', 4, lambda: s.page.click('#deck-B .ov canvas', position={'x': 200, 'y': 30}))
    do('drag A wave', 4, lambda: (s.page.mouse.move(600, s.page.locator('#wave-A').bounding_box()['y'] + 15), s.page.mouse.down(),
                                  s.page.mouse.move(420, s.page.locator('#wave-A').bounding_box()['y'] + 15, steps=4), s.page.mouse.up()))
    s.wait(10)
    ended = now()
    got = s.heard()
    a, b = got['clicks'][0], got['clicks'][1]
    bar = s.js('(booth.decks.B.sync && wrap(barNum(booth.decks.B, pos(booth.decks.B)) - barNum(booth.decks.A, pos(booth.decks.A)), 4))')
    found = offsets(a, b, began, ended)
    steady = offsets(a, b, began, ended, edges)
    worst, at = max(steady)
    every = sorted(x for x, _ in found)
    print(f'\n  {ended - began:.0f} s, {len(found)} beats of A: worst {worst * 1000:.2f} ms (at {at - began:.1f} s), '
          f'median {every[len(every) // 2] * 1000:.2f} ms; {sum(x > 0.01 for x in every)} of all beats over 10 ms '
          f'(within 0.15 s of a jump); bar off by {bar:.3f} beats')
    assert ended - began > 60 and len(steady) > 110
    assert worst < 0.010
    assert sum(x > 0.010 for x in every) <= len(edges), 'a jump costs one beat at the most'
    assert abs(bar) < 0.05, 'the bars line up, not only the beats'
    assert len(b) >= len(a) - len(edges)
    s.shot('synced')
    s.close()


def test_keep_pitch_and_half_tempo(browser, stub):
    s = Booth(browser, stub, tap=True)
    s.load('A', 'Morning Drive')
    s.load('B', 'City Lights')
    s.tab('B', 'tempo')
    s.press('B', 'keep-pitch')
    s.press('A', 'play')
    s.press('B', 'sync')
    s.press('B', 'play')
    s.wait(1)
    began, edges = s.js('booth.ctx.currentTime'), []

    def do(seconds, action):
        s.wait(seconds)
        edges.append(s.js('booth.ctx.currentTime'))
        action()

    s.wait(8)
    steady = s.js('booth.ctx.currentTime')
    s.tab('B', 'loops')
    loop = 'button[aria-label="Loop 4 beats"]'
    do(0, lambda: s.page.click(f'#deck-B {loop}'))
    do(5, lambda: s.page.click(f'#deck-B {loop}'))
    do(3, lambda: s.page.click('#deck-B button:has-text("Ahead 4")'))
    do(3, lambda: s.tempo('A', 3))
    s.wait(6)
    ended = s.js('booth.ctx.currentTime')
    got = s.heard()
    a, b = got['clicks'][0], got['clicks'][1]
    calm = max(offsets(a, b, began, steady))[0]
    all_ = sorted(x for x, _ in offsets(a, b, began, ended))
    worst, at = max(offsets(a, b, began, ended, edges + [e + 0.25 for e in edges]))
    print(f'\n  keep pitch, 126 to 120 BPM: worst {calm * 1000:.1f} ms in 8 s of plain play; {ended - began:.0f} s with a loop, '
          f'a jump and a tempo change: worst {worst * 1000:.1f} ms (at {at - began:.1f} s), median {all_[len(all_) // 2] * 1000:.1f} ms, '
          f'{sum(x > 0.025 for x in all_)} of {len(all_)} beats over 25 ms')
    assert calm < 0.025
    assert worst < 0.025
    # half and double: a 63 BPM grid against 126 keeps its speed
    match = s.js("""() => { const slow = { ...booth.decks.A, grid: booth.decks.A.grid, beat: 60 / 62 };
      return matchTempo(slow, booth.decks.B); }""")
    assert match['k'] == 0.5 or match['k'] == 2
    assert abs(match['rate'] - 1) < 0.05
    s.close()


# the lines in the top row of a moving waveform: only beats and bars reach it (the playhead is red, the cue green)
LINES = """() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(['A', 'B'].map(n => {
  const c = document.querySelector(`#wave-${n} canvas`), px = c.getContext('2d').getImageData(0, 0, c.width, 1).data;
  const found = [];
  let sum = 0, weight = 0;
  for (let x = 0; x <= c.width; x++) {
    const [r, g, b, a] = x < c.width ? px.slice(4 * x, 4 * x + 4) : [0, 0, 0, 0];
    if (a > 8 && b > 170 && g > 170 && r > 170) { sum += (x + 0.5) * a; weight += a; }
    else if (weight) { found.push(sum / weight); sum = weight = 0; }
  }
  return { lines: found, width: c.width };
})))))"""


@pytest.mark.parametrize('half', (False, True), ids=('same-tempo', 'half-tempo'))
@pytest.mark.parametrize('size', ('phone', 'landscape', 'desktop'))
def test_beat_lines_of_synced_decks_stand_under_each_other(browser, stub, size, half):
    s = Booth(browser, stub, size)
    s.load('A', 'Morning Drive')
    s.load('B', 'City Lights')
    if half:                                        # the same song, counted at 63 BPM: two beats of A to one of B
        s.js("""() => { const d = booth.decks.B; d.grid = d.kit.cue.beats = d.grid.filter((t, i) => i % 2 === 0);
          d.beat *= 2; d.bpm = 63; }""")
    s.press('A', 'play')
    s.press('B', 'sync')
    s.press('B', 'play')
    s.wait(6.5)                                     # both have beats over the whole width
    assert abs(s.js('booth.decks.B.player.rate') - (60 if half else 120) / (63 if half else 126)) < 0.01
    worst, seen = 0, 0
    for _ in range(5):
        a, b = s.js(LINES)
        width = a['width']
        assert width == b['width']
        # a line cut by an edge or hidden by the playhead has no centre to compare
        usable = lambda x: 3 < x < width - 3 and abs(x - width / 2) > 4
        many, few = a['lines'], [x for x in b['lines'] if usable(x)]
        gap = width / 8 * 0.5                       # pixels between two beats of A
        assert few and few[0] < gap * 2 + 8 and few[-1] > width - gap * 2 - 8, 'the whole width'
        worst = max(worst, *(min(abs(x - y) for y in many) for x in few))
        if not half:
            worst = max(worst, *(min(abs(x - y) for y in b['lines']) for x in many if usable(x)))
        else:
            assert abs(len(many) - 2 * len(b['lines'])) <= 2, 'every second line meets'
        seen += len(few)
        s.wait(0.23)
    print(f'\n  {size}: {seen} beat lines of B compared over {width} px, worst {worst:.2f} px from a line of A')
    assert worst <= 1
    s.shot('realtime-half' if half else 'realtime')
    s.close()


# ── auto mix ────────────────────────────────────────────────────────────────

def test_auto_mix_ends_on_the_other_deck_without_a_gap(browser, stub):
    s = Booth(browser, stub, 'landscape', tap=True)
    s.load('A', 'Quick Start')
    s.press('A', 'play')
    s.wait(1)
    s.js("booth.played.add('one.wav')")          # 120 BPM, but heard already tonight
    began = s.js('booth.ctx.currentTime')
    s.page.click('#keep')
    s.page.wait_for_function("booth.mix && booth.mix.to.track")
    first = s.js('booth.mix.to.track.title')
    assert first == 'Second Wind', 'the nearest tempo'
    s.page.wait_for_function("booth.mix && booth.mix.state === 'on'", timeout=40000)
    s.shot('blending')
    mix_at, length = s.js('booth.mix.began'), s.js('booth.mix.dur')
    assert s.js('booth.decks.B.player.playing && booth.decks.A.player.playing')
    s.page.wait_for_function("booth.mix && booth.mix.from === booth.decks.B", timeout=30000)
    second = s.js('booth.mix.to.track.title')
    assert s.js('!booth.decks.A.player.playing && booth.decks.B.player.playing && booth.x === 1')
    assert s.js('booth.decks.B.xf.gain.value') > 0.99 and s.js('booth.decks.B.eq.swap.gain.value') > 0.99
    s.page.wait_for_function("booth.decks.A.player.playing && booth.x === 0", timeout=45000)
    s.wait(1)
    ended = s.js('booth.ctx.currentTime')
    got = s.heard()
    out = [t for t in got['clicks'][2] if began <= t <= ended]
    gaps = [y - x for x, y in zip(out, out[1:])]
    over = offsets(got['clicks'][0], got['clicks'][1], mix_at + length * 0.3, mix_at + length * 0.7)
    print(f'\n  two blends ({first}, then {second}): {ended - began:.0f} s, longest silence between beats in the output '
          f'{max(gaps):.3f} s (a beat is 0.47 to 0.51 s); beats of the two songs in the first blend: worst {max(over)[0] * 1000:.1f} ms')
    assert ended - began > 55 and len(out) > 100
    assert max(gaps) < 0.62
    assert max(over)[0] < 0.010
    assert stub.posts == []
    s.close()


def test_auto_mix_from_nothing_and_blend_now(browser, stub):
    s = Booth(browser, stub, 'phone')
    s.page.click('#automix')
    s.page.wait_for_function("booth.decks.A.player.playing && booth.mix && booth.mix.state === 'armed'")
    s.page.wait_for_function("document.getElementById('automix').textContent.includes('Blend now')")
    s.page.click('#cancel-mix')
    assert s.js('booth.mix') is None and s.page.inner_text('#automix') == 'Auto mix'
    s.page.click('#automix')
    s.page.wait_for_function('!!booth.mix')
    s.page.click('#automix')                      # tapped again: now
    s.page.wait_for_function("booth.mix && booth.mix.state === 'on'", timeout=5000)
    s.page.fill('#x', '300')                      # a hand on the crossfader takes over
    assert s.js('booth.mix') is None and s.js('booth.decks.A.eq.swap.gain.value') > 0
    assert s.js('booth.decks.A.player.playing && booth.decks.B.player.playing') and stub.stops >= 1
    s.close()


def test_auto_mix_reads_the_missing_tempos_before_it_chooses(browser, stub):
    stub.slow = 3                                    # three songs at the head of the list hold up the reading ahead
    s = Booth(browser, stub, listed=False)
    s.load('A', 'Quick Start')
    s.press('A', 'play')
    s.wait(0.5)
    assert s.js('booth.tracks.filter(t => !t.kit).length') >= 8, 'the list is not read yet'
    asked = time.monotonic()
    s.page.click('#automix')
    s.page.wait_for_function('booth.mix && booth.mix.to.track', timeout=10000)
    took = time.monotonic() - asked
    chosen = s.js('booth.mix.to.track.title')
    print(f'\n  list unread: chose {chosen} after {took:.2f} s')
    assert chosen == 'Morning Drive', 'the same tempo, not the first in the list'
    assert took < 3.5, 'the listener does not wait for the slow ones'
    s.close()


@pytest.mark.parametrize('delay', (1.2, 60), ids=('slow', 'never'))
def test_the_first_choice_waits_two_seconds_at_most_for_the_tempos(browser, stub, delay):
    stub.kit_delay, stub.kits_go = (delay, 'one.wav'), threading.Event()       # only the first song's data is there at once
    s = Booth(browser, stub, listed=False)
    asked = time.monotonic()
    s.page.click('#automix')
    s.page.wait_for_function('booth.decks.A.player.playing', timeout=10000)
    started = time.monotonic()
    s.page.wait_for_function('booth.mix && booth.mix.to.track', timeout=10000)
    chosen, took = s.js('booth.mix.to.track.title'), time.monotonic() - started
    stub.kits_go.set()
    print(f'\n  data after {delay} s: first song after {started - asked:.2f} s, chose {chosen} {took:.2f} s later')
    assert started - asked < 1.0, 'the first song does not wait for the tempos'
    if delay < 2:
        assert chosen == 'Quick Start', 'the same tempo, not the next in the list'
    else:
        assert chosen == 'City Lights' and 1.7 < took < 3.5, 'it goes on with what is known'
    s.close()


# ── the song that is coming in is not there yet ─────────────────────────────

def hold_back(stub, *names):
    for name in names:
        stub.gates[name] = threading.Event()
    return lambda: [stub.gates[name].set() for name in names]


def longest_silence(s, began, ended):
    out = [began] + [t for t in s.heard()['clicks'][2] if began <= t <= ended] + [ended]
    return max(y - x for x, y in zip(out, out[1:]))


@pytest.mark.parametrize('how', ('blend-now', 'near-the-end', 'load-fails', 'load-fails-near-the-end', 'another-song', 'keep-going',
                                 'keep-going-after-crossfader'))
def test_no_silence_while_the_next_song_is_not_there(browser, stub, how):
    s = Booth(browser, stub, tap=True)
    page = s.page
    coming = 'next.wav' if how.startswith('keep-going') else 'two.wav'
    let_go = hold_back(stub, coming)
    if how.startswith('load-fails'):
        stub.spoiled.add(coming)
    s.load('A', 'Quick Start')                        # 36 s long
    if how.startswith('keep-going'):
        s.js("booth.played.add('one.wav')")           # so that Second Wind, the slow one, is chosen
    else:
        page.click('#songs')
        page.click('button[aria-label="Load City Lights to deck B"]')
    s.press('A', 'play')
    if how.startswith('keep-going') or 'end' in how:
        s.js('seek(booth.decks.A, 30)')
    s.wait(1)
    began = s.js('booth.ctx.currentTime')
    page.click('#keep' if how.startswith('keep-going') else '#automix')
    page.wait_for_function('!!booth.mix || booth.keepGoing')
    if how == 'keep-going-after-crossfader':
        page.fill('#x', '300')                        # a hand on the crossfader ends the planned blend
    if how in ('blend-now', 'load-fails', 'another-song'):
        s.wait(0.3)
        page.click('#automix')                        # "now"
    s.wait(8 if 'end' in how or how.startswith('keep-going') else 3)     # past the end of the song, or long enough to have faded
    waited = s.js('booth.ctx.currentTime')
    quiet = longest_silence(s, began, waited)
    print(f'\n  {how}: while the next song was not there, longest silence {quiet:.3f} s')
    assert quiet < 0.62, 'the playing song plays on'
    assert s.js('booth.decks.A.player.playing && booth.decks.A.xf.gain.value > 0.5')
    assert 'Loading' in page.inner_text('#automix')
    if how == 'another-song':
        s.load('B', 'Home Run')                       # the person picks another one: auto mix stays on
        assert s.js('!!booth.mix')
    else:
        let_go()
    page.wait_for_function('booth.decks.B.player.playing && !booth.decks.A.player.playing', timeout=30000)
    s.wait(1)
    quiet = longest_silence(s, began, s.js('booth.ctx.currentTime'))
    title = s.js('booth.decks.B.track.title')
    print(f'  blended into {title}; longest silence over it all {quiet:.3f} s')
    assert quiet < 0.62
    assert s.js('booth.decks.A.loopN === 0 && !booth.decks.A.player.loop'), 'the holding loop is let go'
    if how.startswith('load-fails'):
        assert title != 'City Lights'
    else:
        assert title == {'another-song': 'Home Run', 'keep-going': 'Second Wind',
                         'keep-going-after-crossfader': 'Second Wind'}.get(how, 'City Lights')
    let_go()
    s.close()


def test_cancel_lets_go_of_the_holding_loop(browser, stub):
    s = Booth(browser, stub)
    let_go = hold_back(stub, 'two.wav')
    s.load('A', 'Quick Start')
    s.page.click('#songs')
    s.page.click('button[aria-label="Load City Lights to deck B"]')
    s.press('A', 'play')
    s.js('seek(booth.decks.A, 31)')
    s.page.click('#automix')
    s.page.wait_for_function('!!booth.decks.A.player.loop', timeout=8000)
    s.page.click('#cancel-mix')
    assert s.js('booth.mix === null && !booth.decks.A.player.loop && booth.decks.A.loopN === 0')
    let_go()
    s.close()


def test_the_stems_of_the_incoming_song_arrive_during_the_blend(browser, stub):
    s = Booth(browser, stub, tap=True)
    stub.stems.clear()
    let_go = hold_back(stub, 'two-vocal.wav', 'two-instrumental.wav')
    s.page.evaluate('SongKit.options.pollMs = 100')
    s.load('A', 'Quick Start')
    s.load('B', 'City Lights')
    s.press('A', 'play')
    s.wait(1)
    began = s.js('booth.ctx.currentTime')
    s.tab('B', 'voice')
    s.page.click('#deck-B .buy')
    s.page.click('#automix')
    s.page.wait_for_function('!!booth.mix')
    s.page.click('#automix')
    s.page.wait_for_function("booth.mix && booth.mix.state === 'on'", timeout=6000)
    s.wait(1)
    let_go()
    s.page.wait_for_selector('#deck-B .stem-voice', timeout=10000)
    s.page.wait_for_function('!booth.mix && !booth.decks.A.player.playing', timeout=20000)
    s.wait(1)
    quiet = longest_silence(s, began, s.js('booth.ctx.currentTime'))
    print(f'\n  stems in during the blend: longest silence {quiet:.3f} s')
    assert quiet < 0.62 and s.js('booth.decks.B.player.playing && booth.decks.B.player.names.length === 2')
    s.close()


# ── levels ──────────────────────────────────────────────────────────────────

def test_nothing_clips_with_everything_up(browser, stub):
    s = Booth(browser, stub, tap=True)
    s.load('A', 'Loud')
    s.load('B', 'Long Note')      # another pitch: two equal tones could cancel each other, these add up wherever they start
    s.page.fill('#master', '100')
    for deck in 'AB':
        for k in ('low', 'mid', 'high'):
            s.page.fill(f'#deck-{deck} input[data-k="{k}"]', '100')
        s.press(deck, 'play')
    s.page.click('#deck-A .p-fx .pad-horn')
    s.page.click('#deck-A .p-fx .pad-riser')
    s.wait(4)
    peak = s.heard()['peak']
    into = s.js("""async () => { const a = booth.ctx.createAnalyser(); a.fftSize = 8192; booth.master.connect(a);
      await new Promise(r => setTimeout(r, 500)); const d = new Float32Array(8192); a.getFloatTimeDomainData(d);
      return Math.max(...d.map(Math.abs)); }""")
    print(f'\n  peak into the limiter {into:.2f}, peak leaving the page {peak:.3f}')
    assert into > 1.2, 'the test really pushes it'
    assert 0.3 < peak <= 0.991
    s.close()


def test_eq_kills_and_crossfader_is_equal_power(browser, stub):
    s = Booth(browser, stub)
    s.load('A', 'Loud')
    s.press('A', 'play')

    def level():
        s.wait(0.5)
        return s.js("""() => { const a = booth.ctx.createAnalyser(); booth.decks.A.xf.connect(a);
          return new Promise(r => setTimeout(() => { const d = new Float32Array(a.fftSize); a.getFloatTimeDomainData(d);
          booth.decks.A.xf.disconnect(a); r(Math.max(...d.map(Math.abs))); }, 200)); }""")
    flat = level()
    s.page.fill('#deck-A input[data-k="low"]', '-100')
    killed = level()                                # the song is one 90 Hz tone
    print(f'\n  90 Hz tone: {flat:.3f}, with Low at the bottom {killed:.4f}')
    assert flat > 0.5 and killed < flat * 0.02
    for x in (0, 250, 500, 1000):
        s.page.fill('#x', str(x))
        s.wait(0.1)
        a, b = s.js('[booth.decks.A.xf.gain.value, booth.decks.B.xf.gain.value]')
        assert abs(a * a + b * b - 1) < 0.01
    s.close()


# ── money ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('size', ('phone', 'desktop'))
def test_nothing_is_ordered_without_the_price_button(browser, stub, size):
    s = Booth(browser, stub, size)
    page = s.page
    s.load('A', 'City Lights')
    s.load('B', 'Morning Drive')
    s.press('A', 'play')
    for key in ('KeyQ', 'KeyQ', 'KeyW', 'KeyP', 'KeyI', 'KeyR', 'KeyU', 'KeyK', 'ArrowLeft', 'Digit1', 'Digit2', 'Digit4', 'Space'):
        page.keyboard.press(key)
    s.tab('A', 'voice')
    buy = page.locator('#deck-A .buy')
    assert buy.inner_text() == 'Split voice and music: 10 credits'
    s.shot('price')
    page.evaluate("document.querySelector('#deck-A .buy').click()")        # a script, not a person
    s.wait(0.3)
    assert stub.posts == []
    page.evaluate('SongKit.options.pollMs = 100')
    buy.dblclick()
    page.wait_for_selector('#deck-A .stem-voice', state='attached', timeout=10000)
    assert stub.posts.count('stem_separate') == 1
    assert s.js('booth.decks.A.player.names.sort()') == ['instrumental', 'vocal']
    s.close()


def test_the_voice_of_one_over_the_music_of_the_other(browser, stub):
    stub.stems.add('two.wav')
    s = Booth(browser, stub, 'landscape')
    s.load('A', 'Morning Drive')
    s.load('B', 'City Lights')
    for deck, part in (('A', 'music'), ('B', 'voice')):                 # two taps
        s.tab(deck, 'voice')
        s.press(deck, f'stem-{part}')
    for deck in 'AB':
        s.js(LEVELS, deck)
        s.press(deck, 'play')

    def sides(deck):
        """(voice, music) heard going into the deck: the loudest 20 ms of the last second."""
        s.js(f'levels.{deck}.length = 0')
        s.wait(1.2)
        got = s.js(f'levels.{deck}')
        return tuple(max(x[i] for x in got) > 0.01 for i in (0, 1))

    assert sides('A') == (True, False), 'A: the voice alone'
    assert sides('B') == (False, True), 'B: the music alone'
    s.press('A', 'play')
    s.load('A', 'City Lights')
    s.js(LEVELS, 'A')
    s.press('A', 'play')
    assert sides('A') == (True, True), 'a new song starts with both on'
    assert stub.posts == []
    s.close()


def test_split_while_it_plays_then_loop_and_pads(browser, stub):
    s = Booth(browser, stub, 'desktop', tap=True)
    page = s.page
    s.load('A', 'City Lights')
    s.press('A', 'play')
    s.wait(1.5)
    page.evaluate('SongKit.options.pollMs = 100')
    before = s.js('[booth.ctx.currentTime, booth.decks.A.player.time]')
    page.click('#deck-A .buy')
    page.wait_for_selector('#deck-A .stem-voice', timeout=10000)
    s.wait(0.5)
    after = s.js('[booth.ctx.currentTime, booth.decks.A.player.time]')
    lost = (after[0] - before[0]) - (after[1] - before[1])
    assert s.js('booth.decks.A.player.playing') and abs(lost) < 0.06, 'the music goes on from where it was'
    page.click('#deck-A button[aria-label="Loop 2 beats"]')
    loop = s.js('booth.decks.A.player.loop')
    s.wait(3)
    assert loop['a'] - 0.05 <= s.js('booth.decks.A.player.time') <= loop['b'] + 0.05, 'it goes round'
    assert abs((loop['b'] - loop['a']) - 2 * 60 / 126) < 0.001
    page.click('#deck-A .pad-echo')
    page.wait_for_function('!booth.decks.A.player.playing && !booth.decks.A.busy')
    s.wait(0.2)
    assert s.js('booth.decks.A.cut.gain.value') == 1, 'the deck is not left silent'
    s.press('A', 'play')
    s.wait(0.5)
    page.keyboard.press('Digit3')
    page.wait_for_function('!booth.decks.A.player.playing && !booth.decks.A.busy', timeout=4000)
    quiet = len(s.heard()['clicks'][2])
    page.keyboard.press('Digit1')
    s.wait(1)
    assert len(s.heard()['clicks'][2]) > quiet, 'the horn is heard'
    assert stub.posts.count('stem_separate') == 1
    s.close()


def test_auto_mix_with_both_decks_already_heard(browser, stub):
    s = Booth(browser, stub)
    s.load('A', 'Morning Drive')
    s.load('B', 'City Lights')
    s.press('A', 'play')
    s.press('B', 'play')
    s.wait(2)
    was = s.js('booth.decks.B.player.time')
    s.page.click('#automix')
    s.page.wait_for_function("booth.mix && booth.mix.state === 'on'", timeout=5000)
    assert s.js('booth.decks.B.player.playing && booth.decks.B.player.time') > was - 0.5, 'not started again'
    s.close()


# ── the song script: the swap to stems and the vinyl stop ───────────────────

def speed(s, keep, percent):
    s.tab('A', 'tempo')
    if keep:
        s.press('A', 'keep-pitch')
    s.tempo('A', percent)


@pytest.mark.parametrize('keep', (False, True), ids=('varispeed', 'same-pitch'))
def test_split_while_it_plays_no_gap_no_jump(browser, stub, keep):
    s = Booth(browser, stub, 'desktop', tap=True)
    stub.stems.clear()
    page = s.page
    page.evaluate('SongKit.options.pollMs = 100')
    # a long note hears a gap, clicks hear a jump
    for title in ('Long Note', 'City Lights'):
        s.load('A', title)
        if title == 'Long Note':
            speed(s, keep, -5)
        else:
            s.tempo('A', -5)
        s.js(LEVELS, 'A')
        s.press('A', 'play')
        s.wait(2)
        s.js('levels.A.length = 0')
        began = s.js('booth.ctx.currentTime')
        before = s.js('[booth.ctx.currentTime, booth.decks.A.player.positionAt(booth.ctx.currentTime), booth.decks.A.player.rate]')
        s.tab('A', 'voice')
        page.click('#deck-A .buy')
        page.wait_for_selector('#deck-A .stem-voice', timeout=10000)
        page.wait_for_function('!booth.decks.A.retire')
        s.wait(2)
        after = s.js('[booth.ctx.currentTime, booth.decks.A.player.positionAt(booth.ctx.currentTime)]')
        assert s.js('booth.decks.A.player.playing && booth.decks.A.player.names.length === 2')
        jump = (after[1] - before[1]) - (after[0] - before[0]) * before[2]
        if title == 'Long Note':
            got = s.js('levels.A')
            low = min(min(x) for x in got) / 0.3536
            print(f'\n  swap to stems, {"same pitch" if keep else "varispeed"}: quietest 20 ms {low * 100:.0f} % of the note, '
                  f'position off by {jump * 1000:.1f} ms')
            assert len(got) > 100 and low > 0.6, 'no gap'
        else:
            heard = [t for t in s.heard()['clicks'][0] if began - 1 <= t <= s.js('booth.ctx.currentTime')]
            beat = 60 / 126 / 0.95
            uneven = max(abs(y - x - beat) for x, y in zip(heard, heard[1:]))
            print(f'  clicks across the swap: {len(heard)}, spacing off by {uneven * 1000:.1f} ms at most, position by {jump * 1000:.1f} ms')
            assert len(heard) >= 7 and uneven < 0.015, 'no jump'
        assert abs(jump) < 0.015
        s.press('A', 'play')
    s.close()


@pytest.mark.parametrize('keep', (False, True), ids=('varispeed', 'same-pitch'))
def test_vinyl_stop_stops_where_the_record_does(browser, stub, keep):
    s = Booth(browser, stub)
    s.load('A', 'Long Note')
    speed(s, keep, -5)
    s.press('A', 'play')
    s.wait(2)
    at0, place, rate = s.js("""() => { const d = booth.decks.A, t = booth.ctx.currentTime,
      got = [t, d.player.positionAt(t), d.player.rate]; vinylStop(d); return got; }""")
    s.page.wait_for_function('!booth.decks.A.player.playing && !booth.decks.A.busy', timeout=5000)
    stopped = s.js('booth.decks.A.player.time')
    want = place + rate * (0.06 + 1.2 / 2)          # the braking starts 60 ms on and covers half its length
    s.wait(0.5)
    print(f'\n  vinyl stop, {"same pitch" if keep else "varispeed"}: stopped {(stopped - want) * 1000:+.1f} ms from the expected place')
    assert abs(stopped - want) < 0.03
    assert s.js('booth.decks.A.player.time') == stopped
    s.press('A', 'play')
    s.wait(1)
    assert stopped < s.js('booth.decks.A.player.time') < stopped + 1.3, 'it goes on from there'
    s.close()


# ── the ends of a song ──────────────────────────────────────────────────────

SPY = """() => { const d = booth.decks.A, p = d.player; window.asked = [];
  const seek = p.seek.bind(p), loop = p.setLoop.bind(p);
  p.seek = t => { asked.push(['seek', t]); seek(t); };
  p.setLoop = (a, b) => { if (a !== null) asked.push(['loop', a, b]); loop(a, b); }; }"""


def test_no_time_outside_the_song_reaches_the_player(browser, stub):
    s = Booth(browser, stub)
    s.load('A', 'Quick Start')                       # beats every 0.5 s from 0.5 s, 36 s long
    s.js(SPY)
    inside = lambda: [a for a in s.js('asked') if any(t < 0 or t > 36 for t in a[1:])]
    wrong = []

    def check(what, code):
        s.js('asked.length = 0')
        s.js(code)
        wrong.extend((what, x) for x in inside())

    check('back 4 from just after the first beat', '(seek(booth.decks.A, 0.7), asked.length = 0, jumpBeats(booth.decks.A, -4))')
    assert abs(s.js('booth.decks.A.player.time') - 0.2) < 0.01, 'as far from a beat as before'
    check('nudge at the very start', '(seek(booth.decks.A, 0), asked.length = 0, nudge(booth.decks.A, -1))')
    check('longer loop just before the second beat',
          '(seek(booth.decks.A, 1), setLoop(booth.decks.A, 1), seek(booth.decks.A, 0.99), asked.length = 0, setLoop(booth.decks.A, 4))')
    loop = s.js('booth.decks.A.player.loop')
    assert abs(loop['b'] - loop['a'] - 2) < 1e-6, f'four beats, not {(loop["b"] - loop["a"]) * 2:.1f}'
    check('16 beats at the end', '(setLoop(booth.decks.A, 0), seek(booth.decks.A, 34), asked.length = 0, setLoop(booth.decks.A, 16))')
    loop = s.js('booth.decks.A.player.loop')
    assert abs(loop['b'] - loop['a'] - 8) < 1e-6, 'sixteen whole beats'
    check('ahead 4 at the end', '(setLoop(booth.decks.A, 0), seek(booth.decks.A, 35), asked.length = 0, jumpBeats(booth.decks.A, 4))')
    assert s.js('booth.decks.A.player.time') <= 36
    assert wrong == []
    # a vinyl stop in the last moment: the deck ends at the end
    s.js('seek(booth.decks.A, 35.7)')
    s.press('A', 'play')
    s.wait(0.05)
    s.js('asked.length = 0')
    s.js('vinylStop(booth.decks.A)')
    s.page.wait_for_function('!booth.decks.A.player.playing && !booth.decks.A.busy', timeout=5000)
    assert inside() == [] and 35.7 < s.js('booth.decks.A.player.time') <= 36
    s.close()


def test_stems_are_only_taken_when_they_are_there(browser, stub):
    s = Booth(browser, stub)
    got = s.js("""() => [ { instrumental: '/i' }, { vocal: '/v' }, { vocal: '/v', drums: '/d', bass: '/b' } ].map(stems =>
      stemSet({ stems, has: part => !!(stems.vocal && (stems.instrumental || (stems.drums && stems.bass))) }))""")
    real = s.js("""async () => { const kit = await SongKit.load('two.wav'); kit.stems = { instrumental: '/i' };
      return stemSet(kit); }""")
    assert got[:2] == [None, None] and real is None
    assert sorted(got[2]) == ['bass', 'drums', 'vocal'] and all(got[2].values())
    s.close()


def test_a_bought_split_that_does_not_load_is_not_called_ready(browser, stub):
    s = Booth(browser, stub)
    s.load('A', 'City Lights')
    s.tab('A', 'voice')
    s.js('SongKit.options.pollMs = 100')
    s.js("window.said = []; new MutationObserver(() => said.push(document.getElementById('toast').textContent))"
         ".observe(document.getElementById('toast'), { childList: true })")
    stub.stems_gone = True
    s.page.click('#deck-A .buy')
    s.page.wait_for_function('said.length > 0', timeout=10000)
    s.wait(0.5)
    told = s.js('said.join(" / ")')
    assert 'are ready' not in told, told
    assert 'paid' in told and 'saved' in told
    stub.stems_gone = False                           # the next tap loads what was bought, free
    assert s.page.inner_text('#deck-A .buy') == 'Load voice and music: free'
    s.page.click('#deck-A .buy')
    s.page.wait_for_selector('#deck-A .stem-voice', timeout=10000)
    assert 'are ready' in s.js('said.join(" / ")') and stub.posts.count('stem_separate') == 1
    assert s.errors and all('404' in e for e in s.errors), s.errors     # the missing files, and nothing else
    s.errors.clear()
    s.close()


# ── songs that have little or nothing ───────────────────────────────────────

def test_a_song_with_only_its_audio_and_a_broken_one(browser, stub):
    s = Booth(browser, stub, 'phone', tap=True)
    page = s.page
    s.load('A', 'Old Tape')
    assert 'BPM unknown, no sync' in page.inner_text('#deck-A .ov')
    assert page.is_disabled('#deck-A .sync') and page.is_disabled('#deck-A button[aria-label="Loop 4 beats"]')
    s.load('B', 'Morning Drive')
    assert page.is_disabled('#deck-B .sync'), 'nothing to sync to'
    s.press('A', 'play')
    s.wait(1.5)
    assert s.js('booth.decks.A.player.time') > 0.8 and len(s.heard()['clicks'][2]) >= 1
    s.press('A', 'cue')
    assert s.js('!booth.decks.A.player.playing && booth.decks.A.player.time === 0')
    s.shot('nothing-known')
    page.click('#songs')
    page.click('button[aria-label="Load Bad File to deck A"]')
    page.wait_for_function('!!booth.decks.A.error')
    assert 'could not be played' in page.inner_text('#deck-A .ov')
    assert page.is_disabled('#deck-A .play')
    s.press('B', 'play')
    s.wait(0.8)
    assert s.js('booth.decks.B.player.time') > 0.3, 'the other deck goes on'
    # auto mix with a song without a tempo: a plain fade that ends on it
    s.load('A', 'Old Tape')
    page.click('#automix')
    page.wait_for_function('!!booth.mix')
    page.click('#automix')
    page.wait_for_function('booth.decks.A.player.playing && !booth.decks.B.player.playing && booth.x === 0', timeout=20000)
    assert stub.posts == []
    s.close()


# ── the screen ──────────────────────────────────────────────────────────────

CHECK = """() => {
  const seen = e => { const r = e.getBoundingClientRect(); return r.width && r.height && getComputedStyle(e).visibility === 'visible'; };
  const all = [...document.querySelectorAll('#app button, #app input, #app .ov canvas')].filter(seen);
  const name = e => (e.id || e.getAttribute('aria-label') || e.textContent || e.className).trim();
  const rect = e => e.getBoundingClientRect();
  const small = all.filter(e => rect(e).width < 43.5 || rect(e).height < 43.5).map(e => [name(e), Math.round(rect(e).width), Math.round(rect(e).height)]);
  const outside = all.filter(e => { const r = rect(e), box = e.closest('.panel') || document.body, b = box.getBoundingClientRect();
    return r.left < b.left - 1 || r.right > b.right + 1 || r.top < b.top - 1 || r.bottom > b.bottom + 1; }).map(name);
  const over = [];
  all.forEach((a, i) => all.slice(i + 1).forEach(b => { const p = rect(a), q = rect(b);
    if (Math.min(p.right, q.right) - Math.max(p.left, q.left) > 1.5 && Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top) > 1.5) over.push([name(a), name(b)]); }));
  return { small, outside, over, scroll: [document.documentElement.scrollWidth - innerWidth, document.documentElement.scrollHeight - innerHeight] };
}"""


@pytest.mark.parametrize('size', SIZES)
def test_it_fits_the_screen(browser, stub, size):
    s = Booth(browser, stub, size)
    s.shot('empty')
    s.page.click('#songs')
    s.wait(0.3)
    s.shot('songs')
    s.page.click('#close')
    s.load('A', 'Morning Drive')
    s.load('B', 'City Lights')
    s.press('A', 'play')
    s.press('B', 'sync')
    s.press('B', 'play')
    s.wait(5)
    s.page.click('#automix')
    s.page.wait_for_function('!!booth.mix')
    s.wait(4)
    s.shot('playing')
    bad = []
    for tab in ('cues', 'loops', 'sound', 'tempo', 'voice', 'fx'):
        s.tab('A', tab)
        s.tab('B', tab)
        s.wait(0.1)
        got = s.js(CHECK)
        if got['small'] or got['outside'] or got['over'] or max(got['scroll']) > 0:
            bad.append((tab, got))
        if size != 'desktop':
            s.shot(f'tab-{tab}')
    assert bad == []
    s.close()

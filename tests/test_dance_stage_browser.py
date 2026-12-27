"""The dance stage page in a real headless Chromium, against the stand-in of test_song_kit_browser.

The songs are clicks at 120 BPM, one click a beat, and the character's own files are served from src/. An audio
worklet says to the sample where each click is, so where each dancer's clip is can be held against the sound
itself. Skipped without playwright, a browser with WebGL, or ffmpeg.
PAGE=<file> serves another dance-stage.html (to see these tests fail); SHOTS=<dir> keeps screenshots.
"""
import os
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Response, jsonify, request, send_from_directory  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import test_song_kit_browser as kit_test  # noqa: E402
from test_song_kit_browser import SECONDS, SIZES  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SHEET = dict(kit_test.SHEET, hits=[32.0, 60.0],
             energy=[30] * 16 + [50] * 32 + [90] * 32 + [50] * 24 + [90] * 32 + [25] * (SECONDS * 2 - 136),
             sections=[{'t0': 0, 't1': 8, 'kind': 'intro'}, {'t0': 8, 't1': 24, 'kind': 'verse'},
                       {'t0': 24, 't1': 40, 'kind': 'hook'}, {'t0': 40, 't1': 52, 'kind': 'verse'},
                       {'t0': 52, 't1': 68, 'kind': 'hook'}, {'t0': 68, 't1': SECONDS, 'kind': 'outro'}])
# one long chorus: every formation in turn
LONG = dict(SHEET, hits=[], energy=[85] * (SECONDS * 2), sections=[{'t0': 0, 't1': SECONDS, 'kind': 'hook'}])
NAMES = ('clicks', 'long', 'bare', 'library')


SETTINGS = 'dancestage/settings.json'


class Stub(kit_test.Stub):
    read = None            # None, 'fails', or an Event the settings read waits for

    def reset(self):
        super().reset()
        self.read = None

    def kit(self, name):
        kit = super().kit(name)
        if kit['cue']:
            kit['cue'] = {'url': '/x', 'sheet': LONG if name == 'long.mp3' else SHEET}
        return kit

    def app(self):
        app = super().app()

        real = app.view_functions['suno']
        songs = [{'filename': f'{n}.mp3', 'title': n.title(), 'url': f'/generated_music/{n}.mp3',
                  'duration_seconds': SECONDS, 'lyrics': words} for n, words in
                 (('clicks', 'one two'), ('long', 'one two'), ('plain', 'sing this line\nand this one'), ('bare', ''))]

        def suno():
            body = request.get_json(silent=True) or {}
            if (body.get('action') or request.args.get('action')) == 'list':
                return jsonify(songs=songs)
            return real()

        app.view_functions['suno'] = suno

        # the settings file as the server keeps it, ?merge=1 too, with a read that can fail or be slow
        data = app.view_functions['data']

        def settings(path):
            if path != SETTINGS:
                return data(path)
            if request.method == 'GET':
                if self.read == 'fails':
                    return jsonify(error='no'), 500
                if self.read:
                    self.read.wait(60)
            elif request.args.get('merge') == '1':
                self.saved[path] = dict(self.saved.get(path) or {}, **request.get_json())
                return jsonify(ok=True)
            return data(path)

        app.view_functions['data'] = settings

        @app.route('/pages/dance-stage.html')
        def stage_page():
            return Response(Path(os.environ.get('PAGE') or ROOT / 'default-pages' / 'dance-stage.html').read_text(),
                            mimetype='text/html')

        @app.route('/src/<path:path>')
        def src(path):
            return send_from_directory(ROOT / 'src', path,
                                       mimetype='text/javascript' if path.endswith('.js') else None)

        return app


@pytest.fixture(scope='module')
def stand_in(tmp_path_factory):
    stub = Stub(tmp_path_factory.mktemp('dance'))
    server = make_server('127.0.0.1', 0, stub.app(), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stub.url = f'http://127.0.0.1:{server.server_port}'
    yield stub
    server.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(args=['--mute-audio', '--autoplay-policy=no-user-gesture-required',
                                        '--use-angle=metal' if os.uname().sysname == 'Darwin' else '--use-angle=swiftshader',
                                        '--enable-unsafe-swiftshader'])
        except Exception as exc:
            pytest.skip(f'no browser: {exc}')
        yield b
        b.close()


@pytest.fixture
def stub(stand_in):
    stand_in.reset()
    return stand_in


# ── the page ────────────────────────────────────────────────────────────────

VIEWS = {'upright': dict(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True),
         'small': dict(viewport={'width': 360, 'height': 640}, is_mobile=True, has_touch=True),
         'lying': dict(viewport={'width': 844, 'height': 390}, is_mobile=True, has_touch=True),
         'desktop': SIZES['desktop']}


class Page:
    def __init__(self, browser, stub, size='desktop', init=None, **extra):
        self.context = browser.new_context(**VIEWS[size], **extra)
        if init:
            self.context.add_init_script(init)
        self.page, self.size, self.errors = self.context.new_page(), size, []
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.goto(stub.url + '/pages/dance-stage.html')
        self.page.wait_for_selector('.track')

    def js(self, text, arg=None):
        return self.page.evaluate(text, arg)

    def open(self, title, count=None, play=True, stage=True):
        if not self.page.is_visible('#list'):
            self.page.click('#back')
        if count:
            self.js(f'app.count = {count}; app.stage && app.stage.setCount({count})')
        self.page.click(f'.track:has-text("{title}")')
        self.page.wait_for_selector('#bigplay:visible', timeout=60000)
        if stage:
            self.page.wait_for_function('!!app.stage', timeout=60000)
        if play:
            self.page.click('#bigplay')
            self.page.wait_for_function('app.player.playing && app.player.time > 0')

    def seek(self, t):
        self.js(f'app.player.pause(); app.player.seek({t})')
        self.page.wait_for_timeout(350)

    def shot(self, name):
        if os.environ.get('SHOTS'):
            self.page.screenshot(path=f"{os.environ['SHOTS']}/{self.size}-{name}.png")


@pytest.fixture
def make(browser, stub):
    made = []

    def build(size='desktop', **extra):
        p = Page(browser, stub, size, **extra)
        if not p.js("!!document.createElement('canvas').getContext('webgl2')") and 'init' not in extra:
            pytest.skip('this browser cannot draw WebGL')
        made.append(p)
        return p

    yield build
    errors = [e for p in made for e in p.errors]
    for p in made:
        p.context.close()
    assert not errors


# ── in time with the sound ──────────────────────────────────────────────────

LISTEN = """async () => {
  await app.context.audioWorklet.addModule('/rec.js');
  const tap = new AudioWorkletNode(app.context, 'clicks', { outputChannelCount: [2] });
  app.analyser.disconnect(); app.analyser.connect(tap); tap.connect(app.context.destination);
  window.clicks = [];
  tap.port.onmessage = e => { if (e.data[0] === 0) clicks.push(e.data[1]); };
  const dances = (await import('/src/face/mascot/dances.js?v=2'));
  window.seen = [];
  let drawn = -1;
  const look = () => {
    requestAnimationFrame(look);
    const state = app.stage && app.stage.probe.state();
    if (!state || state.frameNo === drawn || !app.player.playing) return;
    drawn = state.frameNo;
    app.stage.probe.dancers().forEach((d, i) => {
      const top = d.layers.find(l => l.weight > 0.999 && l.clip.startsWith('dance_'));
      if (!top) return;
      const info = dances.CLIPS[top.clip.split('|')[0]], fold = dances.tempoOf(top.clip.split('|')[0], app.routine.bpm).fold;
      seen.push([state.heard, i, top.time * info.beats / fold, info.beats / fold, app.map.at(app.player.positionAt(state.heard))]);
    });
  };
  requestAnimationFrame(look);
}"""


def errors_ms(seen, clicks):
    """How far each dancer's clip was from the beat that was heard, in ms. A click is a beat (120 BPM)."""
    out = []
    for heard, who, clip_beats, _, _ in seen:
        before = [c for c in clicks if c <= heard + 0.25]
        if not before:
            continue
        last = min(before[-3:], key=lambda c: abs(c - heard))
        if abs(heard - last) > 0.3:      # just started or just moved: no click to hold it against yet
            continue
        off = clip_beats % 1 - ((heard - last) / 0.5) % 1
        out.append(((off + 0.5) % 1 - 0.5) * 500)
    return out


def test_every_dancer_stays_on_the_beat_for_a_minute_with_pause_seek_and_loop(make):
    p = make()
    p.open('Clicks', count=3, play=False)
    p.js(LISTEN)
    p.page.click('#bigplay')
    wait = p.page.wait_for_timeout
    wait(14000)
    p.page.click('#play')
    wait(1500)
    p.page.click('#play')
    wait(10000)
    p.js('app.player.seek(41)')
    wait(12000)
    p.js('app.player.setLoop(26, 30); app.player.seek(26)')
    wait(14000)
    p.js('app.player.setLoop(null)')
    wait(10000)
    seen, clicks = p.js('seen'), p.js('clicks')
    found = errors_ms(seen, clicks)
    assert len(found) > 1500 and {s[1] for s in seen} == {0, 1, 2}
    worst = sorted(abs(e) for e in found)
    middle, high = worst[len(worst) // 2], worst[int(len(worst) * 0.99)]
    late = [abs(e) for e in found[-len(found) // 5:]]
    print(f'\nbeat error: {len(found)} samples, median {middle:.1f} ms, 99% {high:.1f} ms, '
          f'last fifth median {sorted(late)[len(late) // 2]:.1f} ms')
    assert high < 40
    assert sorted(late)[len(late) // 2] < 25, 'drift'
    # and on the right beat of the bar, not merely on some beat (canon: whole beats later)
    for _, _, clip_beats, turn, beat in seen:
        apart = (clip_beats - beat) % turn
        assert min(apart % 1, 1 - apart % 1) < 0.1


# ── the routine ─────────────────────────────────────────────────────────────

def routine(p, title, count=3):
    p.open(title, count=count, play=False)
    return p.js('app.routine')


def test_the_same_song_gives_the_same_routine_and_a_chorus_comes_back_as_it_was(make):
    p = make()
    first = routine(p, 'Clicks')
    routine(p, 'Long')
    assert routine(p, 'Clicks') == first
    assert make('upright').js('1') == 1
    hooks = [s for s in first['segments'] if s['kind'] == 'hook']
    assert len(hooks) == 2
    for key in ('style', 'formation', 'lead', 'others', 'accent'):
        assert hooks[0][key] == hooks[1][key]
    assert len({s['lead'] for s in first['segments'] if s.get('lead')}) > 1
    # moves change on a downbeat, on the parts of the song or every eight bars
    for s in first['segments'][:-1]:
        assert s['beat'] % 4 == 0 and s['end'] % 4 == 0 and s['end'] - s['beat'] <= 39
    assert {a['kind'] for a in first['accents']} & {'hit'}
    assert first['segments'][-1]['kind'] == 'end'
    styles = [s['style'] for s in routine(p, 'Long')['segments'][:-1]]
    assert {'canon', 'mirror', 'unison'} <= set(styles)


SWEEP = """([from, to, step]) => {
  const low = [], apart = [], jumps = [];
  let before = null;
  for (let beat = from; beat < to; beat += step) {
    const all = app.stage.probe.at(beat);
    all.forEach((d, i) => {
      const toes = [d.bones.LeftToeBase[1], d.bones.RightToeBase[1]];
      low.push([Math.min(...toes) - d.floor - d.lift, Math.max(...toes) - d.floor - d.lift, d.lift]);
      if (before) for (const [name, p] of Object.entries(d.bones)) {
        const q = before[i].bones[name];
        jumps.push([Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]), beat, i, name]);
      }
      all.slice(i + 1).forEach(o => apart.push(Math.hypot(d.bones.Hips[0] - o.bones.Hips[0], d.bones.Hips[2] - o.bones.Hips[2])));
    });
    before = all;
  }
  jumps.sort((a, b) => b[0] - a[0]);
  return { apart: Math.min(...apart, 9), lowMin: Math.min(...low.map(l => l[0])), lowMax: Math.max(...low.map(l => l[0])),
    high: Math.max(...low.map(l => l[1])), lift: Math.max(...low.map(l => l[2])), jump: jumps[0] };
}"""


@pytest.mark.parametrize('size', ['upright', 'desktop'])
def test_no_dancer_walks_into_another_feet_stay_on_the_floor_and_nothing_snaps(make, size):
    p = make(size)
    for title, count in (('Long', 2), ('Long', 3), ('Long', 5), ('Clicks', 3), ('Clicks', 4)):
        p.open(title, count=count, play=False)
        # a sixtieth of a second at 120 BPM is a thirtieth of a beat
        got = p.js(SWEEP, [0, 150, 1 / 30])
        print(f'\n{size} {title} x{count}: closest hips {got["apart"]:.3f}, lower shoe {got["lowMin"]:.4f}..{got["lowMax"]:.4f}, '
              f'other shoe up to {got["high"]:.3f}, largest step of a joint in 1/60 s {got["jump"][0]:.3f} {got["jump"][1:]}')
        assert got['apart'] > 0.25          # heights are 1 = one dancer; a body is about 0.2 wide
        assert -0.002 < got['lowMin'] and got['lowMax'] < 0.002
        assert got['high'] < 0.25
        assert got['jump'][0] < 0.13


# how far the shoe that carries the weight goes over the floor while it is down, at most, as a share of a dancer's height.
# Down: the ball of the foot within 4 mm (of 1) of the floor. Carrying: the other foot is up, or this ankle is nearer the
# hips. A shoe turning on its ball or its heel stays put there, so the nearer to still of the two points counts.
SLIDE = """() => { window.slide = frames => {
  let worst = 0, when = null;
  for (let i = 0; i < frames[0].all.length; i++) for (const s of ['Left', 'Right']) {
    const o = s === 'Left' ? 'Right' : 'Left';
    let run = [];
    const close = at => {
      if (run.length > 3) {
        const far = k => { let m = 0; for (const a of run) for (let j = 0; j < run.length; j += 3) m = Math.max(m, Math.hypot(a[k][0] - run[j][k][0], a[k][2] - run[j][k][2])); return m; };
        const gone = Math.min(far(0), far(1));
        if (gone > worst) { worst = gone; when = [at, i, s]; }
      }
      run = [];
    };
    for (const { at, all } of frames) {
      const d = all[i], b = d.bones, far = n => Math.hypot(b[n + 'Foot'][0] - b.Hips[0], b[n + 'Foot'][2] - b.Hips[2]);
      const down = n => b[n + 'ToeBase'][1] - d.floor < 0.004;
      if (down(s) && (!down(o) || far(s) < far(o) - 0.01)) run.push([b[s + 'ToeBase'], b[s + 'Foot']]); else close(at);
    }
    close('end');
  }
  return { worst, when };
}; }"""


def test_the_shoe_that_carries_the_weight_does_not_slide(make):
    p = make()
    p.open('Clicks', count=1, play=False)
    p.js(SLIDE)
    worst = p.js("""() => Object.fromEntries(['dance_lock_1', 'dance_hiphop_1', 'dance_hiphop_2', 'dance_hiphop_3', 'dance_hiphop_4',
        'dance_hiphop_5', 'dance_hiphop_6', 'dance_funk_1', 'dance_groove_1', 'dance_jazz_1', 'dance_slow_1', 'dance_slow_2',
        'idle_breathe', 'weight_shift', 'walk'].map(clip => {
      const P = app.stage.probe, frames = [];
      for (let i = 0; i <= 960; i++) {
        const b = P.pose(0, [{ clip, time: (i / 960) % 1, weight: 1 }]);
        if (clip === 'walk') for (const q of Object.values(b)) q[2] += i / 960 * P.stride;     // it goes forward as it steps
        const floor = Math.min(b.LeftToeBase[1], b.RightToeBase[1]);
        frames.push({ at: i / 960, all: [{ bones: b, floor }] });
      }
      return [clip, slide(frames).worst];
    }))""")
    print('\nslide per clip, % of height: ' + ', '.join(f'{k} {v * 100:.1f}' for k, v in worst.items()))
    assert max(worst.values()) < 0.03
    # and through whole routines: moves changing, turns, spins, hops to new places, the walk on
    for title, count in (('Clicks', 3), ('Long', 5)):
        p.open(title, count=count, play=False)
        got = p.js("""() => { const frames = [];
            for (let beat = 0; beat < 150; beat += 1 / 30) frames.push({ at: beat, all: app.stage.probe.at(beat) });
            return slide(frames); }""")
        print(f'{title} x{count}: worst slide {got["worst"] * 100:.1f} % at {got["when"]}')
        assert got['worst'] < 0.03, got
    # swaying, with no beat map
    p.open('Bare', count=3)
    frames = p.js("""() => new Promise(done => { const got = [], from = performance.now(); const look = now => {
        got.push({ at: now - from, all: app.stage.probe.dancers() });
        if (now - from < 6000) requestAnimationFrame(look); else done(slide(got)); }; requestAnimationFrame(look); })""")
    assert frames['worst'] < 0.03, frames


def test_the_mouth_is_a_straight_line_that_opens_and_never_smiles(make):
    p = make()
    p.open('Clicks', count=5)
    p.page.click('#play')
    p.page.wait_for_timeout(300)
    for i in range(5):
        rest = p.js(f'app.stage.probe.face({i})')
        assert rest[0] == rest[1] == rest[2] and 4 <= rest[0][1] - rest[0][0] <= 12, (i, rest)
    # drawn and read in one go: the next frame puts the resting mouth back
    sung = p.js('(app.stage.probe.drawFace(0, 1), app.stage.probe.face(0))')
    assert sung[0] == sung[1] == sung[2] and sung[0][1] - sung[0][0] > 35
    assert abs(sum(sung[0]) - sum(rest[0])) <= 2


@pytest.mark.parametrize('size', list(VIEWS))
def test_the_dancers_are_big_in_the_picture(make, size):
    p = make(size)
    for title, count, least, most in (('Clicks', 3, 0.45, 0.60), ('Long', 5, 0.35 if size == 'desktop' else 0.27, 0.60)):
        p.open(title, count=count, play=False)
        tall = p.js("""() => { const got = []; for (let beat = 9; beat < 148; beat += 3.7)
            for (const d of app.stage.probe.at(beat, true)) got.push(d.tall); return got; }""")
        print(f'\n{size} x{count}: dancers {min(tall) * 100:.0f} to {max(tall) * 100:.0f} % of the picture height')
        assert least <= min(tall) and max(tall) <= most


def test_only_the_backing_dancers_are_recoloured(make):
    p = make()
    p.open('Clicks', count=3, play=False)
    got = p.js('[0, 1, 2].map(i => app.stage.probe.colours(i))')
    lead, one, two = got
    assert lead['tinted'] is False and lead['Accent'] == lead['own']['Accent'] and lead['M_CRT_Plastic'] == lead['own']['M_CRT_Plastic']
    assert one['tinted'] and two['tinted'] and one['M_CRT_Plastic'] != lead['M_CRT_Plastic'] != two['M_CRT_Plastic']


def test_quality_follows_the_pages_own_work_and_comes_back(make):
    p = make('lying')
    p.open('Clicks', count=3, play=False)
    feed = lambda ms, n: p.js(f'for (let i = 0; i < {n}; i++) app.stage.probe.judge({ms})')
    level = lambda: p.js('app.stage.probe.state().quality')
    p.js('app.stage.probe.hold(true)')       # only the numbers fed here are judged
    feed(2, 400)
    assert level() == 0
    p.js("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true })")
    feed(60, 600)
    p.js('delete document.hidden')
    p.js('app.loading = true')
    feed(60, 600)
    p.js('app.loading = false')
    assert level() == 0, 'a hidden tab or a loading song says nothing about the device'
    feed(30, 235)
    assert level() == 1
    assert p.js("document.getElementById('gl').width / document.getElementById('gl').clientWidth") >= 1
    feed(3, 600)
    assert level() == 0
    feed(30, 1000)
    assert level() == 3
    assert p.js("document.getElementById('gl').width / document.getElementById('gl').clientWidth") >= 1


def test_a_browser_that_gives_few_frames_keeps_full_quality(make):
    p = make(init="""(() => { window.requestAnimationFrame = f => setTimeout(() => f(performance.now()), 50); })()""")
    p.open('Clicks', count=3)
    p.page.wait_for_timeout(14000)
    assert p.js('app.stage.probe.state().quality') == 0


def choose(p, what):
    p.page.click('#gear')
    with p.page.expect_response(lambda r: SETTINGS in r.url and r.request.method == 'POST'):
        p.page.click(what)


def test_a_failed_settings_read_does_not_lose_the_stored_choices(make, stub):
    stub.saved[SETTINGS] = {'count': 4, 'calm': True}
    stub.read = 'fails'
    p = make()
    p.open('Clicks', play=False)
    choose(p, '#count-row button:has-text("2")')
    assert stub.saved[SETTINGS] == {'count': 2, 'calm': True}
    p.page.click('#settings-close')
    choose(p, '#calm')
    assert stub.saved[SETTINGS]['count'] == 2


def test_a_choice_made_before_the_settings_arrive_wins_over_them(make, stub):
    stub.saved[SETTINGS] = {'count': 4, 'calm': True}
    stub.read = threading.Event()
    p = make()
    p.open('Clicks', play=False)
    choose(p, '#count-row button:has-text("2")')
    assert not p.js('app.calm'), 'the stored settings have not arrived yet'
    stub.read.set()
    p.page.wait_for_function('app.calm')              # the rest of what was stored is taken
    assert p.js('[app.count, app.stage.count]') == [2, 2]
    assert stub.saved[SETTINGS] == {'count': 2, 'calm': True}


def test_no_words_is_a_small_line_and_the_stage_gets_the_room(make):
    for size in ('desktop', 'upright'):
        p = make(size)
        height = "document.getElementById('stage').clientHeight"
        px = "parseFloat(getComputedStyle(document.getElementById('%s')).fontSize)"
        p.open('Clicks')
        with_words, next_size = p.js(height), p.js(px % 'line-next')
        p.open('Bare')
        assert p.page.inner_text('#line-cur') == 'No words for this song'
        assert p.js(px % 'line-cur') <= next_size
        assert p.js(height) >= with_words + 40, size
        p.shot('no-words')
        p.open('Clicks')
        assert p.js(height) == with_words and p.js(px % 'line-cur') > next_size


def test_a_mirrored_move_is_the_move_seen_in_a_mirror(make):
    p = make()
    p.open('Clicks', count=1, play=False)
    got = p.js("""() => { const P = app.stage.probe, at = c => P.pose(0, [{ clip: c, time: 0.3, weight: 1 }]);
      const a = at('dance_hiphop_2'), b = at(P.mirrored('dance_hiphop_2'));
      return ['Hand', 'ForeArm', 'Foot'].flatMap(n => [['Left', 'Right'], ['Right', 'Left']].map(([x, y]) =>
        Math.hypot(a[x + n][0] + b[y + n][0], a[x + n][1] - b[y + n][1], a[x + n][2] - b[y + n][2]))); }""")
    assert max(got) < 0.03


def test_dance_along_names_the_move_two_beats_ahead_and_turns_the_way_it_says(make):
    p = make()
    p.open('Clicks', count=3)
    p.page.click('#along')
    turn = p.js("app.routine.accents.find(a => a.kind === 'left' || a.kind === 'right')")
    time_of = lambda beat: 0.5 + beat / 2
    p.seek(time_of(turn['beat'] - 3))
    assert f"turn {turn['kind']}" not in p.page.inner_text('#cue')
    p.seek(time_of(turn['beat'] - 1.8))
    assert p.page.inner_text('#cue') == f"next: turn {turn['kind']}"
    for view in ('front', 'behind'):
        if view == 'behind':
            p.page.click('#along-view')
        p.seek(time_of(turn['beat'] + 0.9))
        toes = p.js('app.stage.probe.dancers().map(d => d.screen.LeftToeBase[0] - d.screen.LeftFoot[0])')
        assert all((x < 0) == (turn['kind'] == 'left') for x in toes), (view, toes)
        p.shot(f'along-{view}')


# ── the picture and the words ───────────────────────────────────────────────

COVERED = """() => {
  const words = document.getElementById('words').getBoundingClientRect(), cur = document.getElementById('line-cur');
  const over = ['top', 'stage', 'ctl', 'cue', 'bigplay', 'stage-note', 'settings', 'along-view', 'buy-row', 'parts'].filter(id => {
    const r = document.getElementById(id).getBoundingClientRect();
    return r.width && r.height && r.left < words.right - 1 && r.right > words.left + 1 && r.top < words.bottom - 1 && r.bottom > words.top + 1;
  });
  const hidden = [...cur.querySelectorAll('.w')].filter(w => {
    const r = w.getBoundingClientRect();
    return r.top < words.top - 1 || r.bottom > words.bottom + 1 || r.left < words.left - 1 || r.right > words.right + 1
      || document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) !== w;
  }).length;
  const small = [...document.querySelectorAll('#show button, #show input')].filter(e => {
    const r = e.getBoundingClientRect(); return r.width && r.height && e.id !== 'seek' && (r.width < 43 || r.height < 43);
  }).map(e => e.id || e.textContent);
  const off = [...document.querySelectorAll('#ctl button, #ctl input, #top button')].filter(e => !e.closest('#parts')).filter(e => {
    const r = e.getBoundingClientRect(); return r.width && (r.bottom > innerHeight + 1 || r.right > innerWidth + 1 || r.left < -1);
  }).map(e => e.id || e.textContent);
  return { over, hidden, small, off, font: parseFloat(getComputedStyle(cur).fontSize), words: cur.querySelectorAll('.w').length };
}"""


@pytest.mark.parametrize('size', list(VIEWS))
def test_nothing_covers_the_words_and_faces_and_feet_are_in_the_picture(make, size):
    p = make(size)
    p.open('Clicks', count=3, play=False)
    for t in (0, 12.3):
        if t:
            p.js('app.player.play()')
            p.seek(t)
        got = p.js(COVERED)
        assert got == dict(got, over=[], hidden=0, small=[], off=[]) and got['words'] == 4 and got['font'] >= 20, got
    for extra in ('#along', '#gear'):
        p.page.click(extra)
        p.page.wait_for_timeout(100)
        got = p.js(COVERED)
        assert got == dict(got, over=[], hidden=0, off=[]), (extra, got)
    p.shot('settings')
    p.page.click('#settings-close')
    p.page.click('#along')
    for title, count in (('Clicks', 3), ('Long', 5)):
        p.open(title, count=count, play=False)
        out = p.js("""() => { const bad = []; let small = 9e9;
          for (let beat = 9; beat < 148; beat += 3.7) for (const [i, d] of app.stage.probe.at(beat, true).entries()) {
            const [w, h] = d.size, top = d.screen.HeadTop_End;
            const points = [['head', top[0], top[1] - 6], ['left shoe', ...d.screen.LeftToeBase], ['right shoe', ...d.screen.RightToeBase]];
            for (const [name, x, y] of points) if (x < 0 || x > w || y < 0 || y > h) bad.push([Math.round(beat), i, name, Math.round(x), Math.round(y), w, h]);
            small = Math.min(small, d.screen.LeftToeBase[1] - top[1]);
          }
          return { bad: bad.slice(0, 8), count: bad.length, small }; }""")
        print(f'\n{size} {title} x{count}: smallest dancer {out["small"]:.0f} px tall')
        assert out['count'] == 0, out
        assert out['small'] > (60 if count == 5 else 85)


def test_a_song_without_a_beat_map_sways_and_says_so(make):
    p = make('upright')
    p.open('Bare', count=3)
    assert 'no beat map' in p.page.inner_text('#stage-note')
    assert p.js('app.routine') is None
    p.page.wait_for_timeout(1500)
    clips = p.js('app.stage.probe.dancers().flatMap(d => d.layers.map(l => l.clip))')
    assert set(clips) <= {'idle_breathe', 'weight_shift'}
    assert p.page.inner_text('#line-cur') == 'No words for this song'


def test_no_webgl_is_said_plainly_and_the_song_still_plays(make):
    p = make('upright', init="""(() => { const real = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = function (kind, ...a) { return /webgl/.test(kind) ? null : real.call(this, kind, ...a); }; })()""")
    p.open('Clicks', stage=False)
    p.page.wait_for_timeout(3500)
    assert 'cannot draw the 3D stage' in p.page.inner_text('#stage-note')
    assert p.js('app.player.time') > 2.5
    assert 'two' in p.page.inner_text('#line-cur')
    p.shot('no-webgl')


# what the side lights give, frame by frame
LIGHT = """ms => new Promise(done => { const got = [], start = performance.now(); let drawn = -1;
  const look = now => { const s = app.stage.probe.state(); if (s.frameNo !== drawn) { drawn = s.frameNo; got.push([now, s.light]); }
    if (now - start < ms) requestAnimationFrame(look); else done(got); };
  requestAnimationFrame(look); })"""


def flashes(got):
    return [t for (_, a), (t, b) in zip(got, got[1:]) if b - a > 0.2]


def test_lights_pulse_at_most_three_times_a_second_and_not_with_calm_lights(make):
    p = make()
    p.open('Clicks')
    p.seek(26)
    p.js('app.player.play()')
    p.page.wait_for_timeout(300)
    up = flashes(p.js(LIGHT, 4000))
    assert 6 <= len(up) <= 10, up
    assert all(sum(1 for q in up if t <= q < t + 1000) <= 3 for t in up)
    p.page.click('#gear')
    p.page.click('#calm')
    assert flashes(p.js(LIGHT, 1500)) == []
    calm = make(reduced_motion='reduce')
    assert calm.js('app.calm') is True


def test_nothing_is_ordered_without_a_click_and_one_click_orders_once(make, stub):
    p = make('upright')
    p.open('Plain', count=2)
    p.page.wait_for_timeout(1500)
    p.open('Clicks')
    p.page.wait_for_timeout(500)
    assert stub.posts == []
    p.open('Plain')
    assert p.page.inner_text('#buy-words') == 'Word timing: 0.5 credits'
    p.page.click('#buy-words')
    p.page.wait_for_function("!document.querySelector('#buy-words')", timeout=30000)
    assert stub.posts == ['timestamped_lyrics']
    assert p.page.inner_text('#line-cur').startswith('bought')
    p.open('Long')
    assert p.page.inner_text('#buy-stems') == 'Separate voice: 10 credits'
    p.js("document.querySelector('#buy-stems').click()")      # made by the page, not the person
    p.page.wait_for_timeout(500)
    assert stub.posts == ['timestamped_lyrics']
    p.page.click('#buy-stems')
    p.js("document.querySelector('#buy-stems') && document.querySelector('#buy-stems').click()")
    p.page.wait_for_function('!!app.mouthData', timeout=60000)
    assert stub.posts.count('stem_separate') == 1
    assert p.js('app.player.names.sort()') == ['mix', 'vocal']
    p.errors[:] = [e for e in p.errors if 'Nothing was ordered' not in e]


def test_drawing_stops_in_a_hidden_tab_and_memory_does_not_grow_from_song_to_song(make):
    p = make()
    p.open('Clicks', count=3)
    p.page.wait_for_timeout(1000)
    first = p.js('app.stage.probe.state().memory')
    for title, count in (('Long', 5), ('Bare', 2), ('Clicks', 3)):
        p.open(title, count=count)
        p.page.wait_for_timeout(700)
    assert p.js('app.stage.probe.state().memory') == first
    p.js("Object.defineProperty(document, 'hidden', { get: () => true, configurable: true }); document.dispatchEvent(new Event('visibilitychange'))")
    n = p.js('app.stage.probe.state().frameNo')
    p.page.wait_for_timeout(600)
    assert p.js('app.stage.probe.state().frameNo') == n
    p.js("delete document.hidden; document.dispatchEvent(new Event('visibilitychange'))")
    p.page.wait_for_function(f'app.stage.probe.state().frameNo > {n}')
    p.js("window.dispatchEvent(new Event('pagehide'))")
    assert p.js('app.stage') is None

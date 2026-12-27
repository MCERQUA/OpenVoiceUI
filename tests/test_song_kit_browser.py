"""song-kit.js and the sing-along page in a real headless Chromium, against a stand-in for /api/suno.

The songs are clicks made with ffmpeg at 120 BPM (voice in the left channel, backing in the right), so
where the sound really is can be measured. Skipped without playwright, a browser or ffmpeg.
KIT=<file> serves another song-kit.js; SHOTS=<dir> keeps the screenshots.
"""
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, Response, jsonify, request, send_file  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SECONDS = 75
BEATS = [k / 2 for k in range(1, SECONDS * 2)]
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; worker-src 'self' blob:")
# counts clicks per channel on the audio thread, to the sample
RECORDER = """
registerProcessor('clicks', class extends AudioWorkletProcessor {
  constructor() { super(); this.last = [-1e9, -1e9]; }
  process(inputs, outputs) {      // passed on: Chromium slows a clock whose output stays silent
    (inputs[0] || []).forEach((data, ch) => outputs[0][ch] && outputs[0][ch].set(data));
    (inputs[0] || []).forEach((data, ch) => data.forEach((v, i) => {
      if (ch < 2 && Math.abs(v) > 0.25) {
        if (currentFrame + i - this.last[ch] > sampleRate * 0.2) this.port.postMessage([ch, (currentFrame + i) / sampleRate]);
        this.last[ch] = currentFrame + i;
      }
    }));
    return true;
  }
});
"""
LINES = [{'t0': t, 't1': t + 3.2, 'words': [{'w': w, 't0': t + i * 0.8, 't1': t + i * 0.8 + 0.7}
                                             for i, w in enumerate(('one', 'two', 'three', 'four'))]}
         for t in range(2, SECONDS - 4, 4)]
SHEET = {'v': 1, 'bpm': 120, 'downbeat': 0, 'beats': BEATS,
         'sections': [{'t0': 0, 't1': 18, 'kind': 'verse'}, {'t0': 18, 't1': 34, 'kind': 'hook'}]}


def tone(path, left, right):
    click = f'0.8*sin(2*PI*1000*t)*gte(t,0.49)*lt(mod(t+0.0000001,0.5),0.01)'
    exprs = '|'.join(click if on else '0' for on in (left, right))
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f"aevalsrc='{exprs}':s=48000:d={SECONDS}",
                    '-b:a', '192k', str(path)], check=True)


class Stub:
    def __init__(self, folder):
        self.folder, self.posts, self.saved, self.polls = folder, [], {}, 0
        tone(folder / 'mix.mp3', True, True)
        tone(folder / 'vocal.mp3', True, False)
        tone(folder / 'instrumental.mp3', False, True)
        self.reset()

    def reset(self):
        self.posts.clear()
        self.polls = 0
        self.stems, self.words = {'clicks.mp3'}, set()
        self.saved.clear()      # the server's kit reads the same lyric file the page does
        self.saved['singalong/lyrics-clicks.json'] = {'lines': LINES, 'source': 'suno', 'offset': 0}

    def kit(self, name):
        if name == 'bare.mp3':
            stems, lyrics, cue = {}, None, None
        else:
            stems = {p: f'/stems/{p}.mp3' for p in ('vocal', 'instrumental')} if name in self.stems else {}
            lyrics = {'lines': LINES, 'source': 'suno', 'offset': 0, 'url': '/x'} if name == 'clicks.mp3' else None
            if name in self.words:
                lyrics = {'words': [{'word': 'bought ', 'startS': 2, 'endS': 3}]}
            cue = {'url': '/x', 'sheet': SHEET}
        missing = [{'part': p, 'action': a, 'note': n} for p, have, a, n in (
            ('lyrics', lyrics, 'timestamped_lyrics', 'paid once, then saved; instrumentals have none'),
            ('stems', stems, 'stem_separate', 'paid: 10 credits vocal + instrumental, 50 all stems')) if not have]
        return {'action': 'song_kit', 'filename': name, 'title': name, 'file': {'url': '/generated_music/' + name},
                'bpm': cue and 120, 'cue': cue, 'lyrics': lyrics, 'stems': stems, 'midi': [], 'cover_images': [],
                'missing': missing}

    def app(self):
        app = Flask(__name__)
        songs = [{'filename': f'{n}.mp3', 'title': n.title(), 'url': f'/generated_music/{n}.mp3', 'duration_seconds': SECONDS,
                  'lyrics': words, 'has_word_sync': False}
                 for n, words in (('clicks', 'one two'), ('plain', 'sing this line\nand this one'), ('bare', ''))]

        @app.after_request
        def csp(resp):
            resp.headers['Content-Security-Policy'] = CSP
            return resp

        @app.route('/pages/sing-along.html')
        def page():
            return Response((ROOT / 'default-pages' / 'sing-along.html').read_text(), mimetype='text/html')

        @app.route('/blank.html')
        def blank():
            return '<!doctype html><script src="/pages/_shared/song-kit.js"></script><button>x</button>'

        @app.route('/rec.js')
        def rec():
            return Response(RECORDER, mimetype='text/javascript')

        @app.route('/pages/_shared/song-kit.js')
        def kit_js():
            return send_file(os.environ.get('KIT') or ROOT / 'canvas-shared' / 'song-kit.js', mimetype='text/javascript')

        @app.route('/generated_music/<name>')
        @app.route('/music/<name>')
        def song(name):
            return send_file(self.folder / 'mix.mp3', conditional=True)

        @app.route('/stems/<name>')
        def stem(name):
            return send_file(self.folder / name, conditional=True)

        @app.route('/api/canvas/data/<path:path>', methods=['GET', 'POST'])
        def data(path):
            if request.method == 'POST':
                self.saved[path] = request.get_json()
                return jsonify(ok=True)
            return jsonify(self.saved.get(path) or {})

        @app.route('/api/music')
        def music():
            return jsonify(tracks=[{'filename': 'library.mp3', 'title': 'Library', 'url_prefix': '/music/'}])

        @app.route('/api/suno', methods=['GET', 'POST'])
        def suno():
            body = request.get_json(silent=True) or {}
            action = body.get('action') or request.args.get('action')
            if action == 'list':
                return jsonify(songs=songs)
            if action == 'song_kit':
                name = request.args['filename']
                if name == 'library.mp3':
                    return jsonify(action='error', response='No song named that.')
                return jsonify(self.kit(name))
            self.posts.append(action)
            if action == 'stem_separate':
                return jsonify(action='generating', task_id='t1')
            if action == 'stem_result':
                self.polls += 1
                if self.polls < 2:
                    return jsonify(action='generating', task_id='t1')
                self.stems.add(body['filename'])
                return jsonify(action='complete')
            if action == 'timestamped_lyrics':
                self.words.add(body['filename'])
                return jsonify(action='timestamped_lyrics', data={})
            return jsonify(action='error', response='not in the stand-in')

        return app


@pytest.fixture(scope='module')
def stand_in(tmp_path_factory):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg not installed')
    stub = Stub(tmp_path_factory.mktemp('songs'))
    server = make_server('127.0.0.1', 0, stub.app(), threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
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


def blank(browser, stub):
    page = browser.new_page()
    page.goto(stub.url + '/blank.html')
    return page


# ── where the sound really is ───────────────────────────────────────────────

OFFLINE = """async keepPitch => {
  const sr = 48000, off = new OfflineAudioContext(2, sr * 40, sr);
  const player = new SongKit.Player({ context: off });
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  player.play();
  const told = [];
  const at = (t, fn) => off.suspend(t).then(async () => { await fn(); off.resume(); });
  for (const t of [3, 7, 15, 22, 24, 30, 36]) at(t, () => told.push([off.currentTime, player.time]));
  at(5, () => player.seek(20));
  at(10, () => player.setRate(0.7, { keepPitch }));
  at(20, () => player.setRate(1, { keepPitch }));
  at(25, () => player.setLoop(40, 42));
  const sound = await off.startRendering();
  return [told, ...[0, 1].map(ch => {
    const data = sound.getChannelData(ch), found = [];
    let last = -sr;
    for (let i = 0; i < data.length; i++) if (Math.abs(data[i]) > 0.25) { if (i - last > sr * 0.2) found.push(i / sr); last = i; }
    return found;
  })];
}"""


def plan(keep_pitch):
    """What was asked of the player (start delay 50 ms, live rate change 20 ms): the stretches it should play."""
    segments = [(0.05, 0.0, 1.0), (5.05, 20.0, 1.0)]                       # (from context time, song time, rate)
    at = lambda t: segments[-1][1] + (t - segments[-1][0]) * segments[-1][2]
    for moment, rate in ((10, 0.7), (20, 1.0)):
        if keep_pitch:
            segments.append((moment + 0.05, at(moment), rate))             # other buffers: started again
        else:
            segments.append((moment + 0.02, at(moment + 0.02), rate))      # same buffers: rate set live
    return segments


def song_time(segments, t):
    start, song, rate = [seg for seg in segments if seg[0] <= t][-1]
    pos = song + (t - start) * rate
    return 40 + (pos - 40) % 2 if start >= 20 and t >= 25 and pos >= 42 else pos    # the loop from 25 s on


def expected_clicks(keep_pitch):
    """Context time of every click."""
    segments = plan(keep_pitch)
    out = []
    for i, (start, song, rate) in enumerate(segments):
        end = segments[i + 1][0] if i + 1 < len(segments) else 40
        stop = {0: 5.0, 1: 10.05 if keep_pitch else 10.02}.get(i, 20.05 if keep_pitch and i == 2 else end)
        t = start
        while t < stop:
            pos = song + (t - start) * rate
            if i == len(segments) - 1 and pos >= 42:                       # the loop from 25 s on
                pos = 40 + (pos - 40) % 2
            out.append((t, pos, rate))
            t += 0.0005
    clicks, seen = [], None
    for t, pos, rate in out:
        beat = int(pos * 2 + 1e-9)
        if beat >= 1 and pos - beat / 2 < 0.002 * rate and seen != beat:
            clicks.append(t)
        seen = beat
    return clicks


@pytest.mark.parametrize('keep_pitch', [False, True], ids=['varispeed', 'same-pitch'])
def test_stems_stay_together_and_where_the_clock_says(browser, stub, keep_pitch):
    page = blank(browser, stub)
    told, left, right = page.evaluate(OFFLINE, keep_pitch)
    clock = max(abs(song - song_time(plan(keep_pitch), t)) for t, song in told)
    page.close()
    apart = max(abs(a - b) for a, b in zip(left, right))
    want = expected_clicks(keep_pitch)
    # a click cut by a seek, or met twice where the loop turns, has no single right answer
    inner = [t for t in want if all(abs(t - edge) > 0.08 for edge in (5, 5.05, 10, 10.05, 20, 20.05, 40))]
    error = [min(abs(t - x) for x in left) for t in inner]
    print(f'\n  offset between stems: {apart * 1000:.2f} ms over {len(left)} clicks; '
          f'click against the plan: worst {max(error) * 1000:.1f} ms, {len(inner)} checked; player.time: worst {clock * 1000:.2f} ms')
    assert len(left) == len(right) and len(left) > 60
    assert apart < 0.001
    assert max(error) < (0.025 if keep_pitch else 0.004)
    assert len(told) == 7 and clock < 0.003


LIVE = """async () => {
  const context = new AudioContext();
  await context.audioWorklet.addModule('/rec.js');
  const recorder = new AudioWorkletNode(context, 'clicks', { channelCount: 2, channelCountMode: 'explicit', outputChannelCount: [2] });
  recorder.connect(context.destination);
  const clicks = [[], []];
  recorder.port.onmessage = e => clicks[e.data[0]].push(e.data[1]);
  const player = new SongKit.Player({ context, output: recorder });
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  await context.resume();
  const wait = s => new Promise(r => setTimeout(r, s * 1000));
  player.play(); await wait(1.2);
  player.seek(3); await wait(1.2);
  await player.setRate(0.7, { keepPitch: true }); await wait(1.5);
  await player.setRate(1, { keepPitch: true }); await wait(0.3);
  player.pause(); await wait(0.4);
  player.play(); await wait(0.5);
  const from = context.currentTime, calls = [];
  SongKit.onBeat(player, { beats: Array.from({ length: 149 }, (_, i) => (i + 1) / 2) },
    b => calls.push({ at: context.currentTime - (context.outputLatency || 0), beat: b.time, time: player.time }));
  await wait(62);
  player.pause();
  const keep = a => a.filter(t => t > from);
  return { left: keep(clicks[0]), right: keep(clicks[1]), calls: calls.slice(1) };
}"""


def test_a_minute_of_real_play(browser, stub):
    page = blank(browser, stub)
    got = page.evaluate(LIVE)
    page.close()
    left, right = got['left'], got['right']
    assert len(left) == len(right) and len(left) >= 118, (len(left), len(right))
    apart = max(abs(a - b) for a, b in zip(left, right))
    base = left[0]
    drift = max(abs((t - base) - i * 0.5) for i, t in enumerate(left))
    own = [abs(c['time'] - c['beat']) for c in got['calls']]
    heard = [min(abs(c['at'] - t) for t in left) for c in got['calls'] if left[0] <= c['at'] <= left[-1] + 0.1]
    print(f'\n  60 s live: offset between stems {apart * 1000:.2f} ms; drift {drift * 1000:.2f} ms; '
          f'beat callback against the player clock worst {max(own) * 1000:.1f} ms, against the click itself worst '
          f'{max(heard) * 1000:.1f} ms, mean {sum(heard) / len(heard) * 1000:.1f} ms ({len(heard)} beats)')
    assert apart < 0.001
    assert drift < 0.004                    # one audio block is 2.7 ms
    assert len(got['calls']) >= 118 and max(own) < 0.03 and max(heard) < 0.05


# ── the page ────────────────────────────────────────────────────────────────

SIZES = {'phone': dict(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True),
         'desktop': dict(viewport={'width': 1280, 'height': 800})}
SMALL = """() => [...document.querySelectorAll('button, input, select, a, label.switch, .swatch, .track, .lyr-line')]
  .filter(e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width && r.height && s.visibility === 'visible' && !(e.matches('.switch input')) && e.textContent !== undefined
      && !(e.classList.contains('lyr-line') && !e.textContent) && r.right > 0 && r.left < innerWidth && r.top < innerHeight; })
  .map(e => { const r = e.getBoundingClientRect(), after = e.matches('label.switch') ? 18 : 0;
    return [e.id || e.className || e.tagName, Math.round(r.width), Math.round(r.height + after)]; })
  .filter(([, w, h]) => w < 44 || h < 44)"""


class Singer:
    def __init__(self, browser, stub, size, **extra):
        self.context = browser.new_context(**SIZES[size], **extra)
        self.page = self.context.new_page()
        self.errors, self.size, self.stub = [], size, stub
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.on('console', lambda m: m.type == 'error' and self.errors.append(m.text))
        self.page.goto(stub.url + '/pages/sing-along.html')

    def pick(self, name, tab=None):
        self.wake()
        self.page.click('#btn-tracks')
        if tab:
            self.page.click(f'#ts-tabs button:has-text("{tab}")')
        self.page.click(f'.track:has-text("{name}")')
        self.page.wait_for_function('deck.playing && deck.time > 0.2')

    def wake(self):                                  # the controls hide themselves while a song plays
        self.page.mouse.move(5, 400)
        self.page.mouse.move(6, 401)
        self.page.wait_for_function("!document.body.classList.contains('chrome-hidden')")
        self.page.wait_for_timeout(500)

    def shot(self, name):
        if os.environ.get('SHOTS'):
            self.wake()
            self.page.wait_for_timeout(300)
            self.page.screenshot(path=f"{os.environ['SHOTS']}/{self.size}-{name}.png")


@pytest.mark.parametrize('size', SIZES)
def test_saved_stems_voice_speed_lines(browser, stub, size):
    s = Singer(browser, stub, size)
    page = s.page
    s.pick('Clicks')
    assert page.is_visible('#voice-row') and page.input_value('#voice') == '100'
    assert page.inner_text('#kara-price') == ''
    s.wake()
    page.fill('#voice', '20')
    page.wait_for_function('state.onStems && stems.playing')
    gains = page.evaluate('Object.fromEntries(stems._tracks.map(t => [t.name, +t.gain.gain.value.toFixed(2)]))')
    assert gains == {'vocal': 0.2, 'instrumental': 1}
    page.click('#mode-karaoke')
    assert page.input_value('#voice') == '0'
    page.click('#mode-sing')
    assert page.input_value('#voice') == '20'
    assert stub.posts == [], 'saved stems cost nothing'
    s.pick('Bare')
    s.pick('Clicks')
    page.wait_for_function('state.onStems && stems.playing && deck.time > 0.2')
    assert page.input_value('#voice') == '20', 'the guide voice is remembered'

    page.click('#btn-practice')
    page.fill('#speed', '70')
    page.wait_for_function('stems.rate === 0.7 && stems._tracks.every(t => t.slow)')
    assert page.evaluate(SMALL) == []
    page.wait_for_timeout(400)
    s.shot('practice')
    page.click('#practice-close')
    page.wait_for_function('deck.time > 4')
    for _ in range(5):                                        # the lit word is the one the audio clock is on
        page.wait_for_timeout(330)
        late = page.evaluate("""() => { lyricTick(); const l = state.lines[state.lineIdx], i = state.wordIdx,
          t = deck.time; if (!l || i < 0 || i >= l.words.length) return 0;
          return Math.max(0, l.words[i].t0 - t, l.words[i + 1] ? t - l.words[i + 1].t0 : 0); }""")
        assert late < 0.05
    page.wait_for_timeout(700)                                # past the line's entrance
    s.shot('singing')

    s.wake()
    target = page.evaluate('state.lines[+document.getElementById("line-next").dataset.line].t0')
    page.click('#line-next')
    assert abs(page.evaluate('deck.time') - (target - 0.15)) < 0.4
    s.wake()
    page.click('#btn-repeat')
    loop = page.evaluate('state.loop')
    assert page.inner_text('#btn-repeat') == 'Repeat: line' and abs(loop['a'] - (target - 0.15)) < 0.01
    page.evaluate('deck.seek(state.loop.b - 0.3)')
    page.wait_for_timeout(1200)
    assert loop['a'] - 0.1 <= page.evaluate('deck.time') < loop['a'] + 2.5, 'the line comes round again'
    s.wake()
    page.click('#btn-repeat')
    assert page.evaluate('state.loop') == {'a': 0, 'b': 18}
    s.wake()
    assert page.evaluate(SMALL) == []
    assert page.evaluate("+document.getElementById('pulse').dataset.beat") > 0
    page.click('#play')
    assert page.evaluate('!deck.playing')
    s.shot('paused')
    page.click('#btn-fx')
    page.wait_for_timeout(400)
    assert page.evaluate(SMALL) == []
    assert s.errors == []
    s.context.close()


@pytest.mark.parametrize('size', SIZES)
def test_nothing_is_ordered_without_the_price_and_a_click(browser, stub, size):
    s = Singer(browser, stub, size)
    page = s.page
    s.pick('Plain')
    assert page.inner_text('#kara-price') == '10 credits'
    assert page.inner_text('#btn-words') == 'Word timing: 0.5 credits'
    assert not page.is_visible('#voice-row') and stub.posts == []
    s.shot('not-yet-bought')
    page.evaluate("document.getElementById('mode-karaoke').click(); document.getElementById('btn-words').click()")
    page.keyboard.press('Space')
    page.wait_for_timeout(300)
    assert stub.posts == []
    s.wake()
    page.evaluate('SongKit.options.pollMs = 100')
    page.dblclick('#mode-karaoke')
    page.wait_for_function('state.onStems', timeout=10000)
    assert stub.posts.count('stem_separate') == 1 and page.input_value('#voice') == '0'
    s.wake()
    page.click('#btn-words')
    page.wait_for_function("state.timingSource === 'suno'")
    assert stub.posts.count('timestamped_lyrics') == 1
    assert s.errors == []
    s.context.close()


@pytest.mark.parametrize('size', SIZES)
def test_songs_with_every_part_missing(browser, stub, size):
    s = Singer(browser, stub, size, reduced_motion='reduce')
    page = s.page
    s.pick('Bare')
    assert not page.is_visible('#voice-row') and not page.is_visible('#btn-words')
    s.shot('nothing-saved')
    s.pick('Library', tab='Library')
    s.wake()
    page.click('#mode-karaoke')
    s.wake()
    page.click('#btn-repeat')
    page.wait_for_timeout(700)
    assert page.evaluate('deck.time') > 0.5 and stub.posts == []
    s.pick('Clicks', tab='AI Generated')
    page.wait_for_timeout(1200)
    assert page.evaluate("document.getElementById('pulse').dataset.beat") is None, 'no pulse with reduced motion'
    assert s.errors == []
    s.context.close()

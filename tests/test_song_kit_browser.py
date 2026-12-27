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
        for name, expr in (('sine', '0.5*sin(2*PI*440*t)'), ('noise', 'random(0)*0.6-0.3')):
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f"aevalsrc='{expr}':s=48000:d={SECONDS}",
                            str(folder / f'{name}.wav')], check=True)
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
            saved = self.saved.get(f'singalong/lyrics-{name[:-4]}.json')
            if not lyrics and saved:        # as the server does: saved lines are lyrics, without word timing
                lyrics = {'lines': saved['lines'], 'source': saved['source'], 'offset': saved['offset'], 'url': '/x'}
            if name in self.words:
                lyrics = {'words': [{'word': 'bought ', 'startS': 2, 'endS': 3}]}
            cue = {'url': '/x', 'sheet': SHEET}
        missing = [{'part': p, 'action': a, 'note': n} for p, have, a, n in (
            ('lyrics', lyrics and (lyrics.get('words') or lyrics.get('source') == 'suno'), 'timestamped_lyrics', 'paid once, then saved; instrumentals have none'),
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
  const sr = 48000, told = [];
  const acts = {
    5: p => p.seek(20),
    10: p => p.setRate(0.7, { keepPitch }),
    20: p => p.setRate(1, { keepPitch }),
    25: p => p.setLoop(40, 42),
  };
  const { player, run } = await offline(40, async (p, now, t) => {
    if ([3, 7, 15, 22, 24, 30, 36].includes(t)) told.push([now, p.time]);
    if (acts[t]) await acts[t](p);
  });
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  player.play();
  const sound = await run();
  return [told, ...[0, 1].map(ch => {
    const data = sound.getChannelData(ch), found = [];
    let last = -sr;
    for (let i = 0; i < data.length; i++) if (Math.abs(data[i]) > 0.25) { if (i - last > sr * 0.2) found.push(i / sr); last = i; }
    return found;
  })];
}"""


def plan(keep_pitch):
    """What was asked of the player (start delay 50 ms, live rate change 20 ms, other buffers 30 ms): the stretches it
    should play."""
    segments = [(0.05, 0.0, 1.0), (5.05, 20.0, 1.0)]                       # (from context time, song time, rate)
    at = lambda t: segments[-1][1] + (t - segments[-1][0]) * segments[-1][2]
    for moment, rate in ((10, 0.7), (20, 1.0)):
        if keep_pitch:
            segments.append((moment + 0.03, at(moment + 0.03), rate))      # other buffers: the old ones run till then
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
        stop = {0: 5.0, 1: 10.03 if keep_pitch else 10.02}.get(i, 20.03 if keep_pitch and i == 2 else end)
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
    page.evaluate(HELP)
    told, left, right = page.evaluate(OFFLINE, keep_pitch)
    clock = max(abs(song - song_time(plan(keep_pitch), t)) for t, song in told)
    page.close()
    apart = max(abs(a - b) for a, b in zip(left, right))
    want = expected_clicks(keep_pitch)
    # a click cut by a seek, or met twice where the loop turns, has no single right answer
    inner = [t for t in want if all(abs(t - edge) > 0.08 for edge in (5, 5.05, 10, 10.03, 20, 20.03, 40))]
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


# ── slowed with the same pitch: made in pieces ──────────────────────────────

# renders offline, stopping eight times a second so the player's timers can run
HELP = """() => {
window.offline = async (seconds, ops, step = 0.125) => {
  const off = new OfflineAudioContext(2, 48000 * seconds, 48000), resume = off.resume.bind(off);
  off.resume = () => Promise.resolve();               // only this loop lets the rendering go on
  const player = new SongKit.Player({ context: off }), chunks = [], schedule = player._schedule;
  player._schedule = function (chunk) {
    chunks.push({ from: this._at + chunk.m / 48000, to: this._at + (chunk.m + chunk.n) / 48000 });
    schedule.call(this, chunk);
  };
  const run = async () => {
    for (let t = step; t < seconds; t += step) {
      off.suspend(t).then(async () => {
        await ops(player, off.currentTime, t);
        await new Promise(r => setTimeout(r, 25));
        resume();
      });
    }
    return off.startRendering();
  };
  return { off, player, chunks, run };
};
}"""
JOINS = """async url => {
  const sr = 48000, { off, player, chunks, run } = await offline(40, () => {});
  await player.load({ vocal: url });
  await player.setRate(0.8, { keepPitch: true });
  player.play();
  const sound = (await run()).getChannelData(0);
  const source = await off.decodeAudioData(await (await fetch(url)).arrayBuffer());
  const channels = [...Array(source.numberOfChannels).keys()].map(c => source.getChannelData(c));
  const [whole] = await SongKit.stretch(channels, 0.8);
  const first = Math.round(chunks[0].from * sr);
  let differs = 0;
  for (let i = first; i < sound.length; i++) differs = Math.max(differs, Math.abs(sound[i] - whole[i - first]));
  const borders = chunks.slice(1).map(c => Math.round(c.from * sr)).filter(b => b < sound.length - sr);
  const level = at => { let e = 0; for (let i = at - 2048; i < at + 2048; i++) e += sound[i] ** 2; return 10 * Math.log10(e / 4096 + 1e-12); };
  const near = new Set(borders.flatMap(b => Array.from({ length: 129 }, (_, i) => b - 64 + i)));
  let atBorder = 0, elsewhere = 0;
  for (let i = first + 1; i < sound.length; i++) {
    const jump = Math.abs(sound[i] - sound[i - 1]);
    if (near.has(i)) atBorder = Math.max(atBorder, jump); else elsewhere = Math.max(elsewhere, jump);
  }
  const middles = borders.map(b => level(b + sr / 2));
  const mean = middles.reduce((a, b) => a + b, 0) / middles.length;
  return { borders: borders.length, differs, atBorder, elsewhere, off: Math.max(...borders.map(b => Math.abs(level(b) - mean))),
    spread: Math.max(...middles.map(m => Math.abs(m - mean))) };
}"""


@pytest.mark.parametrize('signal', ['vocal.mp3', 'sine.wav', 'noise.wav'])
def test_the_pieces_join_without_a_mark(browser, stub, signal):
    page = blank(browser, stub)
    page.evaluate(HELP)
    got = page.evaluate(JOINS, f'/stems/{signal}')
    page.close()
    print(f"\n  {signal}: {got['borders']} joins; differs from the whole song slowed at once by {got['differs']:.1e}; "
          f"level at a join {got['off']:.2f} dB off (mid-piece {got['spread']:.2f}); largest sample step at a join "
          f"{got['atBorder']:.3f}, elsewhere {got['elsewhere']:.3f}")
    assert got['borders'] >= 18
    assert got['differs'] < 1e-6
    assert got['atBorder'] <= got['elsewhere'] * 1.001
    if signal != 'vocal.mp3':                                  # a click track is silence between clicks
        assert got['off'] < 1


LOOPS = """async () => {
  const sr = 48000, ended = [], acts = {
    6: p => p.seek(30),
    12: p => p.setLoop(33.2, 34.4),                    // shorter than a piece; not a whole number of beats
    18: p => p.setLoop(33.2, 40.4),                    // longer than a piece
    30: p => p.setLoop(null),
    36: p => p.setRate(0.7, { keepPitch: true }),
    42: p => p.pause(), 43: p => p.play(),
    50: p => p.seek(70),                               // runs into the end
  };
  const { player, run } = await offline(64, async (p, now, t) => {
    if (acts[t]) await acts[t](p);
  });
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  await player.setRate(0.8, { keepPitch: true });
  player.onended = () => ended.push([player.time, player.playing]);
  player.play();
  // what the player says, asked between the acts
  const ask = [], say = player._pump.bind(player);
  let most = 0;                                      // seconds of slowed sound held at once
  player._pump = () => {
    say();
    most = Math.max(most, player._chunks.reduce((a, c) => a + c.sources[0].buffer.duration, 0));
    if (player.playing) ask.push([player.context.currentTime, player.time, player.rate, player.loop]);
  };
  const sound = await run();
  const clicks = [0, 1].map(ch => {
    const data = sound.getChannelData(ch), found = [];
    let last = -sr;
    for (let i = 0; i < data.length; i++) if (Math.abs(data[i]) > 0.25) { if (i - last > sr * 0.2) found.push(i); last = i; }
    return found;
  });
  return { clicks, ask, ended, most, held: player._chunks.length };
}"""
ACTS = (6, 12, 18, 30, 36, 42, 43, 50)


def test_slowed_stems_through_loops_seeks_and_the_end(browser, stub):
    page = blank(browser, stub)
    page.evaluate(HELP)
    got = page.evaluate(LOOPS)
    page.close()
    left, right = got['clicks']
    assert len(left) == len(right) and len(left) > 70
    apart = max(abs(a - b) for a, b in zip(left, right))
    errors = []
    for sample in left:
        t = sample / 48000
        near = [a for a in got['ask'] if t - 0.6 < a[0] <= t and not any(a[0] - 0.1 <= x <= t + 0.1 for x in ACTS)]
        if not near:
            continue
        at, pos, rate, loop = near[-1]
        pos += (t - at) * rate
        if loop and pos >= loop['b'] - 0.02:
            pos = loop['a'] + (pos - loop['a']) % (loop['b'] - loop['a'])
        errors.append(abs(pos - round(pos * 2) / 2))
    gaps = [(b - a) / 48000 for a, b in zip(left, left[1:]) if not any(a / 48000 - 1 <= x <= b / 48000 for x in ACTS)]
    print(f'\n  slowed, 60 s with loops and seeks: offset between stems {apart} samples over {len(left)} clicks; '
          f'click against player.time worst {max(errors) * 1000:.1f} ms ({len(errors)} checked); '
          f'click spacing {min(gaps):.3f} to {max(gaps):.3f} s')
    assert apart == 0
    assert len(errors) > 60 and max(errors) < 0.016
    assert 0.3 < min(gaps) and max(gaps) < 0.9
    assert got['ended'] == [[75, False]] and got['held'] == 0
    assert 56 < left[-1] / 48000 < 57.2, 'silent once the song is over'
    assert 18 < got['most'] < 25, 'seconds of slowed sound held at once'


LIVE_SLOW = """async ({ late }) => {
  const context = new AudioContext();
  await context.audioWorklet.addModule('/rec.js');
  const recorder = new AudioWorkletNode(context, 'clicks', { channelCount: 2, channelCountMode: 'explicit', outputChannelCount: [2] });
  recorder.connect(context.destination);
  const clicks = [[], []];
  recorder.port.onmessage = e => clicks[e.data[0]].push(e.data[1]);
  const player = new SongKit.Player({ context, output: recorder }), sr = context.sampleRate;
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  await context.resume();
  const chunks = [], schedule = player._schedule, render = player._render;
  player._schedule = function (chunk) {
    chunks.push({ at: this._at, pos: this._pos, rate: this._rate, from: this._at + chunk.m / sr, to: this._at + (chunk.m + chunk.n) / sr });
    schedule.call(this, chunk);
  };
  for (const name of ['_stop', '_replan']) {       // what was scheduled and then taken back says nothing
    const real = player[name];
    player[name] = function (...args) {
      for (const c of chunks) c.to = Math.min(c.to, context.currentTime + 0.03);
      return real.apply(this, args);
    };
  }
  let slowPieces = 0;
  player._render = function (seconds) {             // a phone that needs longer for a piece than the piece lasts
    const chunk = render.call(this, seconds);
    if (slowPieces > 0 && seconds > 1) { slowPieces--; const until = performance.now() + 2700; while (performance.now() < until); }
    return chunk;
  };
  const wait = s => new Promise(r => setTimeout(r, s * 1000));
  const took = async fn => { const a = performance.now(); await fn(); return performance.now() - a; };
  player.play(); await wait(1);
  slowPieces = late;
  const rateMs = await took(() => player.setRate(0.8, { keepPitch: true }));
  const times = [];
  const watch = setInterval(() => times.push(player.time), 50);
  await wait(late ? 12 : 4);
  clearInterval(watch);
  const seekMs = await took(() => player.seek(20)); await wait(3);
  player.setLoop(22, 24); await wait(4);
  player.setLoop(null); await wait(2);
  player.pause(); await wait(0.3); player.play(); await wait(2);
  const heardUntil = context.currentTime - 0.2;
  player.pause();
  return { clicks, chunks, times, rateMs, seekMs, heardUntil };
}"""


def judge(got):
    """Every slowed click against the piece it came from; how often a piece did not follow the one before."""
    left, right = got['clicks']
    assert len(left) == len(right)
    apart = max(abs(a - b) for a, b in zip(left, right))
    errors = []
    for t in left:
        inside = [c for c in got['chunks'] if c['from'] + 0.03 <= t < c['to'] - 0.03]
        if inside and t < got['heardUntil']:
            c = inside[-1]
            pos = c['pos'] + (t - c['at']) * c['rate']
            if 21.9 < pos < 24.1 or pos >= 24:                  # in or after the loop: the same beats round again
                pos = pos % 0.5
                errors.append(min(pos, 0.5 - pos))
            else:
                errors.append(abs(pos - round(pos * 2) / 2))
    back = [a - b for a, b in zip(got['times'], got['times'][1:])]
    return apart, errors, max(back + [0])


def test_a_piece_that_is_not_ready_waits_and_the_clock_stays_true(browser, stub):
    page = blank(browser, stub)
    got = page.evaluate(LIVE_SLOW, {'late': 3})
    page.close()
    apart, errors, back = judge(got)
    holes = [b['from'] - a['to'] for a, b in zip(got['chunks'], got['chunks'][1:]) if 0.001 < b['from'] - a['to'] < 3]
    print(f'\n  late pieces: {len(holes)} waits up to {max(holes):.2f} s; offset between stems {apart * 1000:.2f} ms; '
          f'click against the clock worst {max(errors) * 1000:.1f} ms ({len(errors)}); largest step back of the clock {back * 1000:.1f} ms')
    assert len(holes) >= 2 and apart == 0
    assert len(errors) > 10 and max(errors) < 0.025
    assert back < 0.005


def test_slowed_on_a_cpu_six_times_slower(browser, stub):
    page = blank(browser, stub)
    page.context.new_cdp_session(page).send('Emulation.setCPUThrottlingRate', {'rate': 6})
    got = page.evaluate(LIVE_SLOW, {'late': 0})
    page.close()
    apart, errors, back = judge(got)
    print(f'\n  CPU 6x slower: setRate {got["rateMs"]:.0f} ms, seek {got["seekMs"]:.0f} ms; offset between stems '
          f'{apart * 1000:.2f} ms; click against the clock worst {max(errors) * 1000:.1f} ms ({len(errors)})')
    assert apart == 0 and len(errors) > 10 and max(errors) < 0.025 and back < 0.005
    assert got['rateMs'] < 600


# ── the names pages use ─────────────────────────────────────────────────────

BRAKE = """async ({ rate, keepPitch, loop }) => {
  const sr = 48000, done = [];
  let from, length = 1.2, ahead, after;
  const { player, run } = await offline(10, async (p, now, t) => {
    if (t === 3) ahead = [p.positionAt(now + 1), p.positionAt(now)];
    if (t === 4) after = p.positionAt(now);
    if (t === 5.5) { from = [now, p.positionAt(Math.ceil((now + 0.06) * sr) / sr)]; p.brake(length).then(() => done.push(p.time)); }
  });
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  await player.setRate(rate, { keepPitch });
  if (loop) player.setLoop(...loop);
  player.play();
  const sound = (await run()).getChannelData(0), clicks = [];
  let last = -sr;
  for (let i = 0; i < sound.length; i++) if (Math.abs(sound[i]) > 0.25) { if (i - last > sr * 0.2) clicks.push(i / sr); last = i; }
  return { from, clicks, ahead, after, done, time: player.time, playing: player.playing,
    loud: sound.slice(Math.ceil((from[0] + 1.3) * sr)).reduce((m, v) => Math.max(m, Math.abs(v)), 0) };
}"""


@pytest.mark.parametrize('rate,keep_pitch,loop', [
    (1.0, False, None), (0.8, False, None), (0.8, True, None), (0.8, True, [2, 4.5]), (1.0, False, [2, 4.5])],
    ids=['full-speed', 'varispeed', 'slowed', 'slowed-loop', 'loop'])
def test_brake_stops_like_a_record_and_the_clock_knows_where(browser, stub, rate, keep_pitch, loop):
    page = blank(browser, stub)
    page.evaluate(HELP)
    got = page.evaluate(BRAKE, {'rate': rate, 'keepPitch': keep_pitch, 'loop': loop})
    page.close()
    wrap = lambda p: loop[0] + (p - loop[0]) % (loop[1] - loop[0]) if loop and p >= loop[1] else p
    start, song = got['from'][0] + 0.06, got['from'][1]
    stop = wrap(song + rate * 0.6)
    # during the braking the song has run rate * (t - t * t / 2.4) seconds after t seconds
    errors = []
    for click in [c for c in got['clicks'] if start < c < start + 1.2]:
        t = click - start
        pos = wrap(song + rate * (t - t * t / 2.4))
        errors.append(abs(pos - round(pos * 2) / 2))
    print(f"\n  brake at speed {rate}: stopped at {got['time']:.3f} s (expected {stop:.3f}), {len(errors)} click(s) while "
          f"braking, worst {max(errors, default=0) * 1000:.1f} ms")
    assert not got['playing'] and got['done'] == [got['time']]
    assert abs(got['time'] - stop) < 0.005
    assert got['loud'] < 0.01, 'silent once stopped'
    assert errors and max(errors) < (0.02 if keep_pitch else 0.006)
    assert abs(got['ahead'][0] - got['after']) < 0.001, 'positionAt a second ahead is where the song then is'


NAMES = """async () => {
  const peaks = [], out = {};
  let other;
  const { off, player, run } = await offline(6, async (p, now, t) => {
    if (t === 1) { out.atHeard = [p.positionAt(p.heard), p.time, now - p.heard]; }
    if (t === 2) { other = p.context.createGain(); other.gain.value = 0.5; other.connect(p.context.destination); p.output = other; out.output = p.output === other; }
    if (t === 4) { p.pause(); p.seek(10); p.play({ lead: 0.7 }); out.at = now; }
  });
  out.first = player.output === off.destination;
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  out.names = player.names;
  out.buffers = Object.entries(player.buffers).map(([n, b]) => [n, b.constructor.name, Math.round(b.duration), b === player._tracks.find(t => t.name === n).buffer]);
  player.play();
  const sound = (await run()).getChannelData(0);
  const peak = (a, b) => sound.slice(a * 48000, b * 48000).reduce((m, v) => Math.max(m, Math.abs(v)), 0);
  out.peaks = [peak(0, 2), peak(2.1, 4)];
  out.firstAfter = sound.findIndex((v, i) => i > (out.at + 0.01) * 48000 && Math.abs(v) > 0.1) / 48000;
  out.lead = player._lead;
  out.old = [typeof player._position, typeof player._heard, typeof player._volumes, player._sources.length, player._out.constructor.name, player._tracks.length];
  player.unload();
  out.gone = [player.names, Object.keys(player.buffers)];
  return out;
}"""


@pytest.mark.parametrize('lead', [0.7])
def test_the_public_names(browser, stub, lead):
    page = blank(browser, stub)
    page.evaluate(HELP)
    got = page.evaluate(NAMES)
    page.close()
    assert got['names'] == ['vocal', 'instrumental']
    assert got['buffers'] == [['vocal', 'AudioBuffer', 75, True], ['instrumental', 'AudioBuffer', 75, True]]
    assert got['gone'] == [[], []]
    assert got['first'] and got['output']
    assert abs(got['peaks'][1] / got['peaks'][0] - 0.5) < 0.05, 'the sound goes through the new node'
    at_heard, now, latency = got['atHeard']
    assert at_heard == now and 0 <= latency < 0.1
    # song time 10 is on a beat: the click there is the first sound of the new start
    assert abs(got['firstAfter'] - (got['at'] + lead)) < 0.005, got
    assert got['lead'] == 0.05, 'the lead was for one start'
    assert got['old'] == ['function', 'function', 'object', 2, 'GainNode', 2]


CUT_SHORT = """async keepPitch => {
  const ended = [], done = [], out = {};
  const { player, run } = await offline(8, async (p, now, t) => {
    if (t === 1) p.brake(2).then(() => done.push('paused'));
    if (t === 1.5) { p.pause(); out.paused = [p.playing, p.time]; }
    if (t === 2) { p.play(); p.brake(2).then(() => done.push('played')); }
    if (t === 2.5) { p.play(); out.on = p.playing; }
    if (t === 4) { p.seek(74.8); p.brake(2).then(() => done.push('ran out')); }
    if (t === 7) out.end = [p.playing, p.time];
  });
  await player.load({ vocal: '/stems/vocal.mp3', instrumental: '/stems/instrumental.mp3' });
  await player.setRate(0.8, { keepPitch });
  player.onended = () => ended.push(player.time);
  player.play();
  await run();
  return { ...out, ended, done };
}"""


@pytest.mark.parametrize('keep_pitch', [False, True], ids=['varispeed', 'slowed'])
def test_braking_cut_short(browser, stub, keep_pitch):
    page = blank(browser, stub)
    page.evaluate(HELP)
    got = page.evaluate(CUT_SHORT, keep_pitch)
    page.close()
    assert got['done'] == ['paused', 'played', 'ran out'], got
    assert got['paused'][0] is False and 0.8 < got['paused'][1] < 1.3
    assert got['on'] is True
    assert got['ended'] == [75] and got['end'] == [False, 75]


SPEEDS = """async name => {
  const changes = { 1: [0.8, true], 2: [0.9, true], 3: [0.9, false], 4: [0.8, true], 5: [1, true] }, said = [];
  const { player, run } = await offline(6, async (p, now, t) => {
    if (changes[t]) { said.push(p.time); await p.setRate(changes[t][0], { keepPitch: changes[t][1] }); said.push(p.time); }
  });
  await player.load({ x: '/stems/' + name });
  player.play();
  const sound = (await run()).getChannelData(0);
  let quiet = 0, longest = 0, step = 0;
  for (let i = 4800; i < sound.length; i++) {
    quiet = Math.abs(sound[i]) < 0.02 ? quiet + 1 : 0;
    longest = Math.max(longest, quiet);
    step = Math.max(step, Math.abs(sound[i] - sound[i - 1]));
  }
  return { longest: longest / 48, step, said };
}"""


@pytest.mark.parametrize('signal,step', [('sine.wav', 0.036), ('noise.wav', 0.62)])
def test_a_change_of_speed_leaves_no_hole(browser, stub, signal, step):
    page = blank(browser, stub)
    page.evaluate(HELP)
    got = page.evaluate(SPEEDS, signal)
    page.close()
    print(f"\n  {signal}: five changes of speed, longest near-silence {got['longest']:.2f} ms, largest sample step {got['step']:.3f}")
    assert got['longest'] < 5 and got['step'] <= step
    assert got['said'][::2] == got['said'][1::2], 'the position does not move by the change itself'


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
    page.wait_for_function('stems.rate === 0.7 && stems._chunks.length > 0')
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


OLD_TIMING = [(source, synced) for source in ('estimated', 'aligned', 'manual', 'lrc') for synced in (False, True)]


@pytest.mark.parametrize('source,synced', OLD_TIMING, ids=[f"{a}-{'synced' if b else 'unsynced'}" for a, b in OLD_TIMING])
def test_bought_words_are_the_ones_on_the_page(browser, stub, source, synced):
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    s.pick('Plain')
    # timing saved after the page asked for the song: somebody shifted it, or pasted words
    old = [{'t0': 9, 't1': 10, 'words': [{'w': 'old', 't0': 9, 't1': 10}]}]
    stub.saved['singalong/lyrics-plain.json'] = {'lines': old, 'source': source, 'offset': 1.5}
    page.evaluate(f'state.current.has_word_sync = {str(synced).lower()}')
    s.wake()
    page.evaluate('SongKit.options.pollMs = 100')
    page.click('#btn-words')
    page.wait_for_function("document.getElementById('btn-words').classList.contains('hidden')", timeout=10000)
    shown = "[state.timingSource, state.lines.map(l => l.words.map(w => w.w).join(' ')).join('/'), state.offset]"
    want = ['suno', 'bought', 1.5 if source == 'aligned' else 0]
    assert page.evaluate(shown) == want
    assert stub.saved['singalong/lyrics-plain.json']['source'] == 'suno'
    s.pick('Clicks')
    s.pick('Plain')
    assert page.evaluate(shown) == want, 'and again when the song is picked anew'
    assert stub.posts == ['timestamped_lyrics']
    s.context.close()


@pytest.mark.parametrize('source', ['estimated', 'aligned', 'manual', 'lrc'])
def test_saved_lines_without_word_timing_can_still_be_given_it(browser, stub, source):
    old = [{'t0': 9, 't1': 10, 'words': [{'w': 'old', 't0': 9, 't1': 10}]}]
    stub.saved['singalong/lyrics-plain.json'] = {'lines': old, 'source': source, 'offset': 0}
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    s.pick('Plain')
    assert page.inner_text('#btn-words') == 'Word timing: 0.5 credits' and stub.posts == []
    s.wake()
    page.evaluate('SongKit.options.pollMs = 100')
    page.click('#btn-words')
    page.wait_for_function("state.timingSource === 'suno' && state.lines[0].words[0].w === 'bought'", timeout=10000)
    assert not page.is_visible('#btn-words')
    s.pick('Clicks')
    s.pick('Plain')
    assert not page.is_visible('#btn-words') and page.evaluate('state.timingSource') == 'suno'
    assert stub.posts == ['timestamped_lyrics']
    s.context.close()


OWN = 'singalong/lyrics-plain.own.json'
MAIN = 'singalong/lyrics-plain.json'
SHOWN = "[state.timingSource, state.lines.map(l => l.words.map(w => w.w).join(' ')).join('/'), state.offset]"
MINE = [{'t0': 9, 't1': 10, 'words': [{'w': 'mine', 't0': 9, 't1': 10}]}]


def order_words(s):
    s.wake()
    s.page.evaluate('SongKit.options.pollMs = 100')
    s.page.click('#btn-words')
    s.page.wait_for_function("state.timingSource === 'suno' && state.lines[0].words[0].w === 'bought'", timeout=10000)


def switch(s, to):
    s.wake()
    assert s.page.inner_text('#btn-timing') == ('My timing' if to == 'own' else 'Word timing')
    s.page.click('#btn-timing')
    s.page.wait_for_function(f"(state.timingSource !== 'suno') === {str(to == 'own').lower()}")


def again(s):
    s.page.reload()
    s.pick('Plain')


@pytest.mark.parametrize('source,offset', [('manual', 0), ('lrc', 0.5), ('estimated', 1.5), ('aligned', -1)])
def test_own_timing_is_copied_aside_and_can_be_had_back(browser, stub, source, offset):
    stub.saved[MAIN] = {'lines': MINE, 'source': source, 'offset': offset}
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    s.pick('Plain')
    s.wake()
    assert page.is_visible('#words-note') and page.inner_text('#words-note') == 'Your own timing is kept.'
    assert page.inner_text('#btn-words') == 'Word timing: 0.5 credits' and not page.is_visible('#btn-timing')
    s.shot(f'own-before-{source}')
    order_words(s)
    kept = stub.saved[OWN]
    assert (kept['lines'], kept['source'], kept['offset']) == (MINE, source, offset)
    words = ['suno', 'bought', offset if source == 'aligned' else 0]
    own = [source, 'mine', offset]
    assert page.evaluate(SHOWN) == words and not page.is_visible('#words-note')
    again(s)
    assert page.evaluate(SHOWN) == words
    page.evaluate('state.current.has_word_sync = true')
    switch(s, 'own')
    assert page.evaluate(SHOWN) == own
    again(s)
    assert page.evaluate(SHOWN) == own, 'the choice holds after a reload'
    switch(s, 'words')
    assert page.evaluate(SHOWN)[:2] == words[:2]
    again(s)
    switch(s, 'own')
    assert page.evaluate(SHOWN) == own
    assert stub.posts == ['timestamped_lyrics']
    s.context.close()


def test_a_shift_made_after_going_back_is_kept_too(browser, stub):
    stub.saved[MAIN] = {'lines': MINE, 'source': 'manual', 'offset': 0}
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    s.pick('Plain')
    order_words(s)
    switch(s, 'own')
    s.wake()
    page.click('#nudge-fwd')
    switch(s, 'words')
    assert stub.saved[OWN]['offset'] == 0.5
    switch(s, 'own')
    assert page.evaluate(SHOWN) == ['manual', 'mine', 0.5]
    s.context.close()


def test_the_copy_fails_so_the_saved_timing_is_not_touched(browser, stub):
    saved = {'lines': MINE, 'source': 'manual', 'offset': 0}
    stub.saved[MAIN] = dict(saved)
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    page.route('**/lyrics-plain.own.json', lambda route: route.fulfill(status=500)
               if route.request.method == 'POST' else route.continue_())
    s.pick('Plain')
    order_words(s)
    assert 'was not replaced' in page.inner_text('body')
    assert stub.saved[MAIN] == saved and OWN not in stub.saved
    s.errors.clear()                                  # the refused save shows in the console
    again(s)
    assert page.evaluate(SHOWN) == ['manual', 'mine', 0]
    page.unroute('**/lyrics-plain.own.json')
    switch(s, 'words')                                # the bought words are still to be had
    assert stub.saved[OWN]['lines'] == MINE and stub.saved[MAIN]['source'] == 'suno'
    assert stub.posts == ['timestamped_lyrics']
    s.context.close()


def test_words_that_arrive_by_themselves_keep_a_shift_too(browser, stub):
    stub.saved[MAIN] = {'lines': MINE, 'source': 'estimated', 'offset': 2}
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    s.pick('Clicks')
    stub.words.add('plain.mp3')
    page.evaluate("state.tracks.find(t => t.filename === 'plain.mp3').has_word_sync = true")
    s.pick('Plain')
    assert page.evaluate(SHOWN) == ['suno', 'bought', 0]
    assert stub.saved[OWN]['offset'] == 2 and stub.posts == []
    s.context.close()


@pytest.mark.parametrize('source', ['estimated', 'aligned'])
def test_timing_nobody_touched_needs_no_copy(browser, stub, source):
    stub.saved[MAIN] = {'lines': MINE, 'source': source, 'offset': 0}
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    s.pick('Plain')
    s.wake()
    assert page.is_visible('#btn-words') and not page.is_visible('#words-note')
    order_words(s)
    assert OWN not in stub.saved and not page.is_visible('#btn-timing')
    s.context.close()


@pytest.mark.parametrize('shape', ['phone', 'lying'])
def test_the_timing_buttons_fit_the_phone(browser, stub, shape):
    stub.saved[MAIN] = {'lines': MINE, 'source': 'manual', 'offset': 0}
    s = Singer(browser, stub, 'phone')
    page = s.page
    if shape == 'lying':
        page.set_viewport_size({'width': 844, 'height': 390})
    s.pick('Plain')
    for state in ('offer', 'back'):
        s.wake()
        assert page.evaluate(SMALL) == []
        s.shot(f'{shape}-{state}')
        boxes = page.evaluate("['#btn-repeat', '#btn-words', '#words-note', '#btn-timing', '#play'].map(q => "
                              "document.querySelector(q).getBoundingClientRect()).filter(b => b.width)"
                              ".map(b => [b.left, b.top, b.right, b.bottom])")
        assert all(a >= 0 and b >= 0 and c <= page.viewport_size['width'] and d <= page.viewport_size['height']
                   for a, b, c, d in boxes), boxes
        assert not any(a[0] < b[2] - 1 and b[0] < a[2] - 1 and a[1] < b[3] - 1 and b[1] < a[3] - 1
                       for i, a in enumerate(boxes) for b in boxes[i + 1:]), boxes
        if state == 'offer':
            order_words(s)
    assert s.errors == []
    s.context.close()


def test_a_shift_on_word_timing_survives_going_to_my_timing_and_back(browser, stub):
    words = [{'t0': 2, 't1': 3, 'words': [{'w': 'bought', 't0': 2, 't1': 3}]}]
    stub.words.add('plain.mp3')
    stub.saved[MAIN] = {'lines': words, 'source': 'suno', 'offset': 0.5}
    stub.saved[OWN] = {'lines': MINE, 'source': 'manual', 'offset': 0}
    s = Singer(browser, stub, list(SIZES)[0])
    page = s.page
    s.pick('Plain')
    switch(s, 'own')
    s.wake()
    page.click('#nudge-back')
    again(s)
    assert page.evaluate(SHOWN) == ['manual', 'mine', -0.5]
    switch(s, 'words')
    assert page.evaluate(SHOWN) == ['suno', 'bought', 0.5]
    switch(s, 'own')
    assert page.evaluate(SHOWN) == ['manual', 'mine', -0.5]
    s.context.close()


SCREENS = {'lying': (844, 390), 'lying-small': (667, 375), 'upright': (390, 844), 'upright-small': (360, 640)}
# boxes of the lyric lines and of everything else that is shown, with a name each
BOXES = """() => {
  const seen = e => { const b = e.getBoundingClientRect(), c = getComputedStyle(e);
    return b.width > 0 && b.height > 0 && c.visibility !== 'hidden' && +c.opacity > 0.05; };
  const box = e => { const b = e.getBoundingClientRect();
    return [e.id || e.textContent.trim().slice(0, 20), b.left, b.top, b.right, b.bottom]; };
  const all = q => [...document.querySelectorAll(q)].filter(seen).map(box);
  // where the letters are, not the line's own box: text can spill out of that
  const text = e => { const r = document.createRange(); r.selectNodeContents(e); const q = [...r.getClientRects()], b = e.getBoundingClientRect();
    const clip = getComputedStyle(e).overflow === 'hidden';
    return [e.id, Math.min(...q.map(x => x.left)), Math.max(clip ? b.top : -1e4, Math.min(...q.map(x => x.top))),
      Math.max(...q.map(x => x.right)), Math.min(clip ? b.bottom : 1e4, Math.max(...q.map(x => x.bottom)))]; };
  return { lyrics: [...document.querySelectorAll('.lyr-line:not(:empty)')].filter(seen).map(text),
    others: all('#tp-title, #t-title, #timing-badge.show, #words-note, #hud button, #transport button, #transport input'),
    rows: Math.round(document.getElementById('line-cur').offsetHeight / parseFloat(getComputedStyle(document.getElementById('line-cur')).lineHeight)) };
}"""
LONG = 'and we keep on singing this very long line until it has to take a second row'


def overlaps(a, b):
    return a[1] < b[3] - 1 and b[1] < a[3] - 1 and a[2] < b[4] - 1 and b[2] < a[4] - 1


@pytest.mark.parametrize('saved', ['offer', 'back'])
@pytest.mark.parametrize('screen', SCREENS)
def test_nothing_lies_on_the_lyrics(browser, stub, screen, saved):
    line = lambda t0, t1, text: {'t0': t0, 't1': t1, 'words': [{'w': w, 't0': t0, 't1': t1} for w in text.split()]}
    stub.saved[MAIN] = {'lines': [line(0, 0.1, 'the line before'), line(0.1, 60, LONG), line(60, 70, 'the next line')],
                        'source': 'manual', 'offset': 0}
    stub.stems.add('plain.mp3')                   # the voice slider too: the practice row wraps
    if saved == 'back':
        stub.words.add('plain.mp3')               # words saved as well: the button back and forth
    width, height = SCREENS[screen]
    s = Singer(browser, stub, 'phone', reduced_motion='reduce')
    page = s.page
    page.set_viewport_size({'width': width, 'height': height})
    s.pick('Plain')
    s.wake()
    page.wait_for_timeout(600)
    got = page.evaluate(BOXES)
    s.shot(f'{screen}-{saved}')
    names = [b[0] for b in got['others']]
    assert 'timing-badge' in names and ('t-title' in names) != ('tp-title' in names), names
    assert ('btn-words' in names) == (saved == 'offer') and ('btn-timing' in names) == (saved == 'back'), names
    assert len(got['lyrics']) >= 2 and got['rows'] >= 2, got
    bad = [(a[0], b[0]) for a in got['lyrics'] for b in got['others'] if overlaps(a, b)]
    bad += [(a[0], b[0]) for i, a in enumerate(got['others']) for b in got['others'][i + 1:] if overlaps(a, b)]
    bad += [(b[0], 'off screen') for b in got['lyrics'] + got['others']
            if b[1] < -1 or b[2] < -1 or b[3] > width + 1 or b[4] > height + 1]
    assert not bad, bad
    assert page.evaluate(SMALL) == []
    # controls faded out: the lyrics have the whole height
    page.wait_for_function("document.body.classList.contains('chrome-hidden')", timeout=8000)
    page.wait_for_timeout(900)
    free = page.evaluate("""() => { const e = document.getElementById('lyrics'), c = getComputedStyle(e);
      return (e.clientHeight - parseFloat(c.paddingTop) - parseFloat(c.paddingBottom)) / innerHeight; }""")
    assert free > 0.8 and 'timing-badge' not in [b[0] for b in page.evaluate(BOXES)['others']]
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

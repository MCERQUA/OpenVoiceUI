"""The four song pages inside the app's canvas (tests/canvas_frame.py), in a real headless Chromium.

Layout: every control takes a 44 px finger and nothing of the app lies over it, in each state of each page.
Closing the canvas stops the sound and keeps the place; a song in a page pauses the app's own player.
Skipped without playwright, a browser or ffmpeg. APP_ROOT=<checkout> serves another checkout (to see these
tests fail); SHOTS=<dir> keeps the screenshots.
"""
import shutil
import subprocess
import threading
import time
import urllib.request

import pytest

sync_api = pytest.importorskip('playwright.sync_api')
from flask import Flask, jsonify, request, send_file  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from tests.canvas_frame import CHROME, SIZES, App, add_app_routes  # noqa: E402

SONGS = {'one': ('Morning Drive Along The River Road', 120), 'two': ('City Lights', 126), 'three': ('Second Wind', 122)}
SECONDS = 40
LINES = ['The kettle sings a little tune', 'The window opens to the sea', 'A paper kite goes up at noon',
         'And pulls a string of light for me'] * 3


def sheet(bpm):
    step = 60 / bpm
    beats = [round(k * step, 5) for k in range(1, int((SECONDS - 0.1) / step))]
    return {'v': 1, 'bpm': bpm, 'downbeat': 0, 'beats': beats, 'sections': [
        {'t0': 0, 't1': 8, 'kind': 'intro'}, {'t0': 8, 't1': 24, 'kind': 'verse'},
        {'t0': 24, 't1': 34, 'kind': 'hook'}, {'t0': 34, 't1': SECONDS, 'kind': 'outro'}]}


def stand_in_app(folder):
    app = Flask(__name__)
    add_app_routes(app)
    for name, (_, bpm) in SONGS.items():
        step = 60 / bpm
        expr = f'0.5*sin(2*PI*440*t)*lt(mod(t,{step}),0.2)'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f"aevalsrc='{expr}':s=44100:d={SECONDS}",
                        str(folder / f'{name}.wav')], check=True)

    @app.route('/generated_music/<name>')
    def song(name):
        return send_file(folder / name, conditional=True)

    @app.route('/api/music')
    def music():
        return jsonify(tracks=[]) if request.args.get('action') == 'list' else jsonify(action='stop')

    @app.route('/api/suno', methods=['GET', 'POST'])
    def suno():
        action = (request.get_json(silent=True) or {}).get('action') or request.args.get('action')
        if action == 'list':
            return jsonify(songs=[{'filename': f'{n}.wav', 'title': t, 'url': f'/generated_music/{n}.wav',
                                   'duration_seconds': SECONDS, 'lyrics': '\n'.join(LINES)} for n, (t, _) in SONGS.items()])
        name = request.args.get('filename', 'one.wav')
        title, bpm = SONGS[name[:-4]]
        return jsonify(action='song_kit', filename=name, title=title, bpm=bpm,
                       file={'url': '/generated_music/' + name, 'duration': SECONDS},
                       cue={'url': '/x', 'sheet': sheet(bpm)}, lyrics=None, stems={}, midi=[], cover_images=[],
                       missing=[{'part': 'stems', 'action': 'stem_separate', 'note': 'paid: 10 credits'}])

    return app


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg not installed')
    srv = make_server('127.0.0.1', 0, stand_in_app(tmp_path_factory.mktemp('songs')), threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{srv.server_port}'
    srv.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(args=['--mute-audio'])
        except Exception as exc:
            pytest.skip(f'no browser: {exc}')
        yield b
        b.close()


# Each control must take a 44 px finger: its centre and the points 21 px to each side lead to it, both in the page
# and in the app around it (nothing of the app lies over it, nothing is off screen). A list is scrolled to each.
AUDIT = """([scope, selector]) => {
  const frame = document.getElementById('canvas-iframe'), doc = frame.contentDocument, win = frame.contentWindow;
  const roots = [...doc.querySelectorAll(scope)], faults = [];
  const found = roots.flatMap(r => [...(r.matches(selector) ? [r] : []), ...r.querySelectorAll(selector)]);
  const name = e => e.id || e.getAttribute('aria-label') || e.title || e.textContent.trim().slice(0, 24) || e.tagName;
  if (!found.length) return ['no control at all in ' + scope];
  const scrolled = new Map();
  for (const e of found) {
    let opacity = 1, shown = e.getClientRects().length > 0;
    for (let n = e; n; n = n.parentElement) {
      const s = win.getComputedStyle(n);
      opacity *= +s.opacity;
      if (s.visibility === 'hidden') shown = false;
    }
    // a button that waits for a song is dimmed, and still must be in its place
    if (!shown || (opacity < 0.05 && !e.disabled) || e.type === 'hidden') continue;
    // only what the person can scroll: a box with overflow auto or scroll
    for (let n = e.parentElement; n; n = n.parentElement) {
      const s = win.getComputedStyle(n), r = e.getBoundingClientRect(), o = n.getBoundingClientRect();
      const down = /auto|scroll/.test(s.overflowY) && n.scrollHeight > n.clientHeight;
      const along = /auto|scroll/.test(s.overflowX) && n.scrollWidth > n.clientWidth;
      if (!down && !along) continue;
      if (!scrolled.has(n)) scrolled.set(n, [n.scrollTop, n.scrollLeft]);
      if (down) n.scrollTop += r.top + r.height / 2 - (o.top + o.height / 2);
      if (along) n.scrollLeft += r.left + r.width / 2 - (o.left + o.width / 2);
    }
    const r = e.getBoundingClientRect(), at = frame.getBoundingClientRect(), bad = new Set();
    const x = r.left + r.width / 2, y = r.top + r.height / 2;
    for (const [dx, dy] of [[0, 0], [-21, 0], [21, 0], [0, -21], [0, 21]]) {
      const px = x + dx, py = y + dy;
      if (px < 0 || py < 0 || px >= win.innerWidth || py >= win.innerHeight) { bad.add('off screen'); continue; }
      const over = document.elementFromPoint(px + at.left, py + at.top);
      if (over !== frame) { bad.add('under the app: ' + (over && (over.id || over.closest('[id]')?.id || over.className))); continue; }
      const hit = doc.elementFromPoint(px, py);
      if (!(hit && (e === hit || e.contains(hit)))) bad.add(dx || dy ? 'smaller than 44 px' : 'covered by ' + (hit && name(hit)));
    }
    if (bad.size) faults.push(`${name(e)} [${Math.round(r.left)},${Math.round(r.top)} ${Math.round(r.width)}x${Math.round(r.height)}]: ${[...bad].join(', ')}`);
  }
  for (const [n, [top, left]] of scrolled) { n.scrollTop = top; n.scrollLeft = left; }
  return faults;
}"""
# (the DJ booth's two moving waveforms are lower than a finger on a short screen; its own test leaves them out too)
CONTROLS = 'button, input, textarea, label.switch, .track, .swatch, .ov canvas'


def faults_of(app, scope):
    return app.page.evaluate(AUDIT, [scope, CONTROLS])


@pytest.fixture
def open_app(browser, server):
    apps = []

    def make(size):
        apps.append(App(browser, server, size))
        return apps[-1]

    yield make
    for app in apps:
        errors = app.errors
        app.context.close()
        assert not errors, errors


def test_the_shell_stands_where_the_app_stands(open_app):
    """The boxes come from the app's sources; if they are gone, the layout tests would prove nothing."""
    app = open_app('upright')
    app.page.evaluate("CanvasControl.show()")
    for selector in CHROME:
        box = app.page.locator(selector).first.bounding_box()
        assert box and box['width'] >= 25 and box['height'] >= 20, selector
    assert 'allow-same-origin' in app.page.get_attribute('#canvas-iframe', 'sandbox')


# ── layout ──────────────────────────────────────────────
SING_READY = "typeof state === 'object' && state.tracks.length"
DJ_READY = "typeof booth === 'object' && booth.tracks.length"
BEAT_READY = "typeof app === 'object' && app.tracks.length"
DANCE_READY = "typeof app === 'object' && app.songs && app.songs.length"


@pytest.mark.parametrize('size', SIZES)
def test_sing_along_fits(open_app, size):
    app = open_app(size)
    frame = app.open('sing-along', SING_READY)
    faults = {'start': faults_of(app, '#idle, #hud, #transport')}
    app.shot('sa-start')
    app.press('#idle-pick')
    time.sleep(0.6)
    faults['list'] = faults_of(app, '#track-sheet')
    faults['titles cut'] = frame.evaluate(
        "[...document.querySelectorAll('.track .t')].filter(t => t.scrollWidth > t.clientWidth + 1).map(t => t.textContent)")
    app.shot('sa-list')
    app.press('.track >> nth=0')
    frame.wait_for_function("!audio.paused && state.lines.length", timeout=15000)
    frame.evaluate("closePanels()")
    time.sleep(0.8)
    frame.evaluate("showChrome()")
    time.sleep(0.6)
    faults['playing'] = faults_of(app, '#hud, #transport')
    app.shot('sa-playing')
    for button, panel in (('#btn-practice', '#practice'), ('#btn-fx', '#fxpanel'), ('#btn-lyredit', '#lyr-modal')):
        frame.evaluate("showChrome()")
        time.sleep(0.5)
        app.press(button)
        time.sleep(0.6)
        faults[panel] = faults_of(app, panel)
        app.shot('sa-' + panel[1:])
        frame.evaluate("closePanels(); document.getElementById('lyr-modal').classList.remove('open')")
        time.sleep(0.5)
    assert not {k: v for k, v in faults.items() if v}


@pytest.mark.parametrize('size', SIZES)
def test_dj_booth_fits(open_app, size):
    app = open_app(size)
    frame = app.open('dj-booth', DJ_READY)
    faults = {'empty': faults_of(app, '#app')}
    app.shot('dj-empty')
    app.press('#songs')
    time.sleep(0.4)
    faults['list'] = faults_of(app, '#sheet')
    app.shot('dj-list')
    app.press('.song button >> nth=0')
    frame.wait_for_function("booth.decks.A.track && !booth.decks.A.loading", timeout=15000)
    frame.evaluate("document.getElementById('sheet').classList.remove('open')")
    app.press('#songs')
    app.press('.song button >> nth=3')
    frame.wait_for_function("booth.decks.B.track && !booth.decks.B.loading", timeout=15000)
    frame.evaluate("document.getElementById('sheet').classList.remove('open')")
    time.sleep(0.5)
    tabbed = frame.locator('#deck-A .tabs').is_visible()
    for n, tab in enumerate(('cues', 'loops', 'sound', 'tempo', 'voice', 'pads')):
        if tabbed:
            app.press(f'#deck-A .tabs button >> nth={n}')
            app.press(f'#deck-B .tabs button >> nth={n}')
            short = frame.evaluate("[...document.querySelectorAll('.panel.on')].map(p => p.clientHeight).filter(h => h < 44)")
            if short:
                faults[f'{tab} height'] = short
        faults[tab] = faults_of(app, '#app')
        app.shot(f'dj-{tab}')
        if not tabbed:
            break
    if size == 'desktop':       # a computer shows the whole booth at once: the pads are not cut off by the bar
        more = frame.evaluate("document.getElementById('app').scrollHeight - document.getElementById('app').clientHeight")
        if more > 0:
            faults['desktop scrolls'] = more
    faults['labels cut'] = frame.evaluate("""[...document.querySelectorAll('#app button')].filter(b =>
      b.getClientRects().length && (b.scrollWidth > b.clientWidth + 1 || b.scrollHeight > b.clientHeight + 1))
      .map(b => b.textContent.trim())""")
    faults['cut by its panel'] = frame.evaluate("""[...document.querySelectorAll('.panel .note, .panel button')].filter(n => {
      const p = n.closest('.panel'); return n.getClientRects().length && !/auto|scroll/.test(getComputedStyle(p).overflowY)
        && n.getBoundingClientRect().bottom > p.getBoundingClientRect().bottom + 1; }).map(n => n.textContent)""")
    assert not {k: v for k, v in faults.items() if v}


@pytest.mark.parametrize('size', SIZES)
def test_beat_game_fits(open_app, size):
    app = open_app(size)
    frame = app.open('beat-game', BEAT_READY)
    faults = {'list': faults_of(app, '#scr-list')}
    app.shot('bg-list')
    app.press('#songs > * >> nth=0')
    frame.wait_for_function("app.screen === 'setup' && !document.getElementById('start').disabled", timeout=15000)
    faults['setup'] = faults_of(app, '#scr-setup')
    app.shot('bg-setup')
    app.press('#start')
    frame.wait_for_function("app.screen === 'play'", timeout=15000)
    faults['play'] = faults_of(app, '#pause-btn')
    app.shot('bg-play')
    app.press('#pause-btn')
    faults['pause'] = faults_of(app, '#scr-pause')
    app.shot('bg-pause')
    frame.evaluate("openTiming('list')")
    faults['timing'] = faults_of(app, '#scr-timing')
    app.shot('bg-timing')
    assert not {k: v for k, v in faults.items() if v}


@pytest.mark.parametrize('size', SIZES)
def test_dance_stage_fits(open_app, size):
    app = open_app(size)
    frame = app.open('dance-stage', DANCE_READY)
    faults = {'list': faults_of(app, '#list')}
    app.shot('ds-list')
    app.press('#songs > * >> nth=0')
    frame.wait_for_function("app.player && app.player.duration && !app.loading", timeout=20000)
    time.sleep(1)
    faults['stage'] = faults_of(app, '#top, #ctl')
    app.shot('ds-stage')
    assert not {k: v for k, v in faults.items() if v}


# ── closing the canvas ──────────────────────────────────
# page: (ready, start a song, position, sounding, ask it to start again from a script, as a late load would)
PAGES = {
    'sing-along': (SING_READY, "selectTrack(state.tracks[0])", "deck.time", "!audio.paused", "deck.play()"),
    'dj-booth': (DJ_READY, "load(booth.decks.A, booth.tracks[0]).then(() => play(booth.decks.A))",
                 "booth.decks.A.player.time", "booth.decks.A.player.playing", "play(booth.decks.A)"),
    'beat-game': (BEAT_READY, "openSong(app.tracks[0]).then(startGame)", "player.time",
                  "!!player && player.playing", "player.play()"),
    'dance-stage': (DANCE_READY, "openSong(app.songs[0]).then(() => { if (!app.player.playing) toggle(); })",
                    "app.player.time", "!!app.player && app.player.playing", "app.player.play()"),
}


@pytest.mark.parametrize('name', PAGES)
def test_closing_the_canvas_stops_the_sound_and_keeps_the_place(open_app, name):
    ready, start, position, sounding, again = PAGES[name]
    app = open_app('desktop')
    frame = app.open(name, ready)
    app.page.mouse.click(640, 300)                    # the sound may start after a touch
    frame.evaluate(f"void ({start})")
    frame.wait_for_function(f"{sounding} && {position} > 1.5", timeout=30000)
    app.page.evaluate("CanvasControl.hide()")
    time.sleep(0.3)
    assert not frame.evaluate(sounding), 'still sounding 0.3 s after closing'
    at = frame.evaluate(position)
    app.page.evaluate("CanvasControl.hide()")         # a second time changes nothing
    frame.evaluate(f"void ({again})")                  # something late asks for the sound
    time.sleep(1.2)
    assert not frame.evaluate(sounding)
    assert abs(frame.evaluate(position) - at) < 0.05 and at > 1
    app.page.evaluate("CanvasControl.show()")
    time.sleep(1)
    assert not frame.evaluate(sounding), 'it must wait for the person to press play'
    assert abs(frame.evaluate(position) - at) < 0.05
    frame.evaluate(f"void ({again})")
    frame.wait_for_function(sounding, timeout=5000)


def test_a_song_asked_for_while_the_page_loads_closed_stays_silent(open_app):
    app = open_app('desktop')
    app.page.evaluate("CanvasControl.openPage('sing-along.html'); CanvasControl.hide()")
    app.page.wait_for_function("document.getElementById('canvas-iframe').contentWindow.location.pathname.endsWith('sing-along.html')")
    frame = app.page.query_selector('#canvas-iframe').content_frame()
    frame.wait_for_function(SING_READY, timeout=20000)
    frame.evaluate("void selectTrack(state.tracks[0])")
    time.sleep(2.5)
    assert frame.evaluate("audio.paused")
    # another page inside the closed canvas, and closing it again
    app.page.evaluate("document.getElementById('canvas-iframe').src = '/pages/dj-booth.html'; CanvasControl.hide()")
    app.page.wait_for_function("document.getElementById('canvas-iframe').contentWindow.location.pathname.endsWith('dj-booth.html')")
    frame = app.page.query_selector('#canvas-iframe').content_frame()
    frame.wait_for_function(DJ_READY, timeout=20000)
    frame.evaluate("void load(booth.decks.A, booth.tracks[0]).then(() => play(booth.decks.A))")
    time.sleep(2.5)
    assert not frame.evaluate("booth.decks.A.player.playing")


@pytest.mark.parametrize('name', PAGES)
def test_a_song_in_a_page_pauses_the_app_player(open_app, name):
    ready, start, _, sounding, _ = PAGES[name]
    app = open_app('desktop')
    frame = app.open(name, ready)
    app.page.mouse.click(640, 300)
    assert app.page.evaluate('musicCalls') == []
    frame.evaluate(f"void ({start})")
    frame.wait_for_function(sounding, timeout=30000)
    app.page.wait_for_function("musicCalls.length > 0", timeout=15000)     # the 3D stage can hold the page a while
    assert set(app.page.evaluate('musicCalls')) == {'pause'}


# ── a line still to come ────────────────────────────────
@pytest.mark.parametrize('name, ready, start, seek', [
    ('sing-along', SING_READY, "selectTrack(state.tracks[0])", "deck.pause(); deck.seek({t})"),
    ('dance-stage', DANCE_READY, "openSong(app.songs[0])", "app.player.seek({t})"),
])
def test_a_line_is_dim_until_it_is_sung(open_app, name, ready, start, seek):
    app = open_app('desktop')
    frame = app.open(name, ready)
    app.page.mouse.click(640, 300)
    frame.evaluate(f"void ({start})")
    lines = 'state.lines' if name == 'sing-along' else 'app.lines'
    offset = 'state.offset' if name == 'sing-along' else 'app.offset'
    frame.wait_for_function(f"{lines}.length > 2", timeout=20000)
    time.sleep(1)
    # two lines with a gap of 8 seconds between them, the first sung from second 4
    frame.evaluate(f"""{lines}.splice(0, {lines}.length, ...[[4, 6, 'first line'], [14, 16, 'second line']].map(
        ([t0, t1, text]) => ({{t0, t1, text, words: text.split(' ').map((w, k) => ({{w, t0: t0 + k, t1: t0 + k + 1}}))}})));
      {offset} = 0; if (typeof shown === 'object') shown.line = -2; else state.lineIdx = -1;""")

    def dim(t):
        frame.evaluate(seek.format(t=t))
        time.sleep(0.6)
        return frame.evaluate("""() => { let o = 1; for (let n = document.querySelector('#line-cur .w'); n; n = n.parentElement)
          o *= +getComputedStyle(n).opacity; return [document.querySelector('#line-cur').textContent.trim(), o < 0.6]; }""")

    assert dim(0) == ['first line', True]
    assert dim(4.2) == ['first line', False]
    assert dim(9) == ['second line', True]          # the gap: the next line is already up
    assert dim(14.5) == ['second line', False]


def test_dance_stage_offers_word_timing_for_a_song_with_only_lines(open_app):
    app = open_app('desktop')
    frame = app.open('dance-stage', DANCE_READY)
    frame.evaluate("void openSong(app.songs[0])")
    frame.wait_for_function("app.kit && app.player && app.player.duration && !app.loading", timeout=20000)
    offered = frame.evaluate("""() => {
      app.kit.lyrics = { lines: [{ t0: 4, t1: 6, text: 'first line' }], words: null, source: 'suno', offset: 0 };
      app.kit.missing.lyrics = { note: 'paid: 0.5 credits' };      // the server: there are words to add
      resolveWords(null); renderBuy();
      return !!document.getElementById('buy-words');
    }""")
    assert offered


# ── a sample that is never put in the document ──────────
@pytest.mark.parametrize('answer', ['playing', 'late', 'late, opened again'])
def test_closing_the_canvas_silences_a_voice_sample(open_app, server, answer):
    app = open_app('desktop')
    providers = {'providers': [{'provider_id': 'made-up', 'name': 'Made up', 'status': 'active', 'voices': ['robin']}]}
    app.page.route('**/api/tts/providers', lambda r: r.fulfill(json=providers))
    asked = []                                      # held back until the test answers it
    app.page.route('**/api/tts/generate', lambda r: asked.append(r))
    with urllib.request.urlopen(f'{server}/generated_music/one.wav') as tone:
        wav = tone.read()
    frame = app.open('audio-clip-creator', "!!document.querySelector('.voice-play')")
    frame.evaluate("""() => { window.samples = []; const play = HTMLMediaElement.prototype.play;
      HTMLMediaElement.prototype.play = function () { samples.push(this); return play.call(this); }; }""")
    app.press('.voice-play')
    app.page.wait_for_timeout(300)
    assert len(asked) == 1
    if answer == 'playing':
        asked[0].fulfill(body=wav, content_type='audio/wav')
        frame.wait_for_function('samples.length && !samples[0].paused && samples[0].currentTime > 0.3')
        app.page.evaluate('CanvasControl.hide()')
    else:
        app.page.evaluate('CanvasControl.hide()')
        app.page.wait_for_timeout(300)
        if answer != 'late':
            app.page.evaluate('CanvasControl.show()')
            app.page.wait_for_timeout(300)
        asked[0].fulfill(body=wav, content_type='audio/wav')
    app.page.wait_for_timeout(1000)
    assert frame.evaluate('samples.every(a => a.paused)'), 'the voice keeps talking'
    assert not frame.evaluate("!!document.querySelector('.voice-play.playing')"), 'the button still shows Stop'

"""services/quick_cues.py: the sheet made the moment a song arrives. Needs ffmpeg and numpy."""
import array
import importlib.util
import json
import os
import re
import threading
import sys
import types
import random
import shutil
import wave

import pytest

from services import quick_cues, song_cues, suno_lyrics

_REAL_FIND_SPEC = importlib.util.find_spec
needs_audio = pytest.mark.skipif(not (shutil.which('ffmpeg') and _REAL_FIND_SPEC('numpy')),
                                 reason='ffmpeg or numpy missing')

SR = 22050


def _wav(path, seconds=40, bpm=120, noise=False):
    rnd = random.Random(1)
    pcm = array.array('h', bytes(2 * SR * seconds))
    if noise:
        for i in range(len(pcm)):
            pcm[i] = rnd.randint(-3000, 3000)
    else:
        step = int(SR * 60 / bpm)
        for n, start in enumerate(range(step // 2, len(pcm) - 2000, step)):
            for i in range(2000):
                pcm[start + i] = int(rnd.randint(-1, 1) * (20000 if n % 4 == 0 else 9000) * (1 - i / 2000))
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


@pytest.fixture
def box(tmp_path, monkeypatch):
    pages, gen, music = tmp_path / 'pages', tmp_path / 'generated', tmp_path / 'music'
    for d in (pages, gen, music):
        d.mkdir()
    monkeypatch.setattr(song_cues, 'CUES_DIR', pages / '_data' / 'song-cues')
    monkeypatch.setattr(song_cues, 'REQUESTS_DIR', pages / '_data' / 'song-cues' / 'requests')
    monkeypatch.setattr(song_cues, 'CANVAS_PAGES_DIR', pages)
    monkeypatch.setattr(quick_cues, '_available', None)
    monkeypatch.setattr(quick_cues, 'DB_PATH', tmp_path / 'db' / 'usage.db')
    monkeypatch.setattr(quick_cues, 'CANVAS_PAGES_DIR', pages)
    monkeypatch.setattr(quick_cues, 'GENERATED_MUSIC_DIR', gen)
    monkeypatch.setattr(quick_cues, 'MUSIC_DIR', music)
    monkeypatch.setattr(suno_lyrics, 'CACHE_DIR', pages / '_data' / 'singalong')
    monkeypatch.setattr(suno_lyrics, 'GENERATED_MUSIC_DIR', gen)
    return pages, gen, music


@pytest.fixture
def stubbed(box, monkeypatch):
    """No ffmpeg, no numpy: what the analysis would say is given. For all that is about files."""
    found = {'duration': 40.0, 'mix': [0.1] * 80, 'beats': [i * 0.5 for i in range(1, 79)], 'downbeat': None,
             'onset': [1.0] * 80, 'certain': True}
    monkeypatch.setattr(quick_cues, '_analyse', lambda audio: dict(found))
    monkeypatch.setattr(quick_cues, '_available', True)
    return box


def _sheet(pages, name='song'):
    return json.loads((pages / '_data' / 'song-cues' / f'cues-{name}.json').read_text())


@needs_audio
def test_upload_gets_a_valid_marked_sheet_on_the_beat(box):
    pages, _, music = box
    _wav(music / 'song.wav')
    assert quick_cues.make(music / 'song.wav') == 'written'
    cue = _sheet(pages)
    assert quick_cues.cuelib().validate(cue) == []
    assert cue['made_by'] == 'quick' and cue['src_bytes'] == (music / 'song.wav').stat().st_size
    assert abs(cue['bpm'] - 120) < 2.5
    off = [abs((t - 0.25) % 0.5) for t in cue['beats']]
    assert len(off) > 60 and sorted(min(o, 0.5 - o) for o in off)[len(off) // 2] < 0.04
    assert cue['leads'] == [] and cue['instruments'] == {}
    assert quick_cues.make(music / 'song.wav') == 'skipped'


@needs_audio
def test_uncertain_tempo_is_left_out(box):
    pages, _, music = box
    _wav(music / 'song.wav', noise=True)
    assert quick_cues.make(music / 'song.wav') == 'written'
    cue = _sheet(pages)
    assert cue['beats'] == [] and cue['bpm'] is None and cue['downbeat'] is None and cue['energy']


@pytest.mark.usefixtures('stubbed')
@pytest.mark.parametrize('owned', ['size', None])
def test_a_heavy_sheet_is_never_overwritten(box, owned):
    pages, _, music = box
    _wav(music / 'song.wav')
    d = pages / '_data' / 'song-cues'
    d.mkdir(parents=True)
    heavy = {'v': 1, 'slug': 'song'}
    if owned:
        heavy['src_bytes'] = (music / 'song.wav').stat().st_size
    (d / 'cues-song.json').write_text(json.dumps(heavy))
    assert quick_cues.make(music / 'song.wav') == 'skipped'
    assert _sheet(pages) == heavy


@pytest.mark.usefixtures('stubbed')
def test_a_stale_heavy_sheet_is_set_aside_not_lost(box):
    pages, _, music = box
    _wav(music / 'song.wav')
    d = pages / '_data' / 'song-cues'
    d.mkdir(parents=True)
    (d / 'cues-song.json').write_text(json.dumps({'v': 1, 'src_bytes': 7}))
    assert quick_cues.make(music / 'song.wav') == 'written'
    assert len(list(d.glob('cues-song.json.stale-*.old'))) == 1


@pytest.mark.usefixtures('stubbed')
def test_sections_and_singing_arrive_with_the_word_times(box):
    pages, gen, _ = box
    _wav(gen / 'song.wav')
    words = 'one two three four five six'.split()
    lyrics = '[Verse]\n' + ' '.join(words) + '\n[Chorus]\nred green blue gold grey pink'
    (gen / 'generated_metadata.json').write_text(json.dumps({'song.wav': {'lyrics': lyrics}}))
    assert quick_cues.make(gen / 'song.wav') == 'written'
    assert _sheet(pages)['sections'] == [] and _sheet(pages)['instruments'] == {'vocals': 0.6}
    lines = [{'words': [{'w': w, 't0': t + i, 't1': t + i + 0.5} for i, w in enumerate(ws)]}
             for t, ws in ((5, words), (20, 'red green blue gold grey pink'.split()))]
    out = suno_lyrics.cache_path('song.wav')
    out.parent.mkdir(parents=True)
    out.write_text(json.dumps({'source': 'suno', 'lines': lines}))
    assert quick_cues.add_sections('song.wav') is True
    cue = _sheet(pages)
    assert [s['kind'] for s in cue['sections'] if s['src'] == 'lyrics'] == ['verse', 'hook']
    assert quick_cues.cuelib().validate(cue) == []


@pytest.mark.usefixtures('stubbed')
def test_instrumental_says_nobody_sings(box):
    pages, gen, _ = box
    _wav(gen / 'song.wav')
    (gen / 'generated_metadata.json').write_text(json.dumps({'song.wav': {'lyrics': '[Instrumental]'}}))
    quick_cues.make(gen / 'song.wav')
    assert _sheet(pages)['instruments'] == {'vocals': 0.0}


@needs_audio
def test_a_broken_file_and_a_slow_analysis_only_log(box, monkeypatch, caplog):
    pages, _, music = box
    (music / 'bad.mp3').write_bytes(b'not audio')
    assert quick_cues.schedule(music / 'bad.mp3') is True
    quick_cues._queue.join()
    _wav(music / 'song.wav')
    monkeypatch.setattr(quick_cues, 'TIME_LIMIT_S', 0.01)
    assert quick_cues.schedule(music / 'song.wav') is True
    quick_cues._queue.join()
    assert 'TimeoutExpired' in caplog.text and 'bad.mp3 failed' in caplog.text
    assert not list((pages / '_data').rglob('cues-*.json'))


def test_the_paid_answer_keeps_loudness_and_score(box, monkeypatch):
    class Reply:
        status_code, text = 200, ''

        def json(self):
            return {'code': 200, 'data': {'alignedWords': [{'word': 'hi', 'startS': 1, 'endS': 2}],
                                          'waveformData': [0.1, 0.9], 'hootCer': 0.2}}
    monkeypatch.setattr(suno_lyrics, 'post_timestamped_lyrics', lambda *a, **k: Reply())
    monkeypatch.setattr(suno_lyrics, 'CALL_LOG', box[1] / 'calls.jsonl')
    assert suno_lyrics.fetch_once(task_id='t', audio_id='a', filename='x.mp3', api_key='k') == 'ok'
    kept = json.loads(suno_lyrics.aligned_path('a').read_text())
    assert kept['waveformData'] == [0.1, 0.9] and kept['hootCer'] == 0.2 and kept['alignedWords']


def _no_numpy(monkeypatch):
    real = quick_cues.subprocess.run

    def run(cmd, *a, **k):
        return types.SimpleNamespace(returncode=1) if cmd[-1] == 'import numpy' else real(cmd, *a, **k)
    monkeypatch.setattr(quick_cues.subprocess, 'run', run)


def test_without_numpy_the_step_is_off_with_one_line_and_songs_are_untouched(box, monkeypatch, caplog):
    pages, gen, _ = box
    (gen / 'song.wav').write_bytes(b'audio')
    _no_numpy(monkeypatch)
    for _ in range(3):
        then = quick_cues.on_song_saved(gen / 'song.wav')
        quick_cues._queue.join()
        assert then() is False
    assert quick_cues.make(gen / 'song.wav') == 'skipped'
    assert caplog.text.count('numpy is not installed') == 1
    assert (gen / 'song.wav').read_bytes() == b'audio' and not (pages / '_data').exists()


def test_the_app_modules_never_import_numpy():
    for name in ('quick_cues.py', 'song_cues.py', 'suno_lyrics.py'):
        text = (quick_cues.DSP.parent / name).read_text()
        assert not re.search(r'^\s*(import|from)\s+(numpy|quick_dsp|services\.quick_dsp)', text, re.M)


@pytest.mark.usefixtures('stubbed')
def test_a_quick_sheet_still_asks_for_the_full_one(box):
    pages, gen, music = box
    _wav(gen / 'song.mp3')
    assert quick_cues.make(gen / 'song.mp3') == 'written'
    req = pages / '_data' / 'song-cues' / 'requests' / 'song.json'
    assert req.is_file()
    req.rename(req.with_suffix('.done'))
    assert song_cues.request('song.mp3', gen / 'song.mp3') is True          # quick is not "done"
    path = pages / '_data' / 'song-cues' / 'cues-song.json'
    full = {k: v for k, v in _sheet(pages).items() if k != 'made_by'}
    path.write_text(json.dumps(full))
    song_cues._SEEN.clear()
    assert song_cues.request('song.mp3', gen / 'song.mp3') is False         # a full one is


def _manager(box, monkeypatch):
    from services.song_manager import SongManager
    pages, gen, music = box
    state = pages.parent / 'db'
    state.mkdir(exist_ok=True)
    monkeypatch.setattr(quick_cues, 'DB_PATH', state / 'usage.db')
    return SongManager(music, gen, state)


@pytest.mark.usefixtures('stubbed')
def test_deleted_and_other_songs_get_no_sheet(box, monkeypatch):
    pages, gen, _ = box
    manager = _manager(box, monkeypatch)
    assert quick_cues.make(gen / 'gone.wav') == 'skipped'
    _wav(gen / 'song.wav')
    manager.change('other', ['generated/song.wav'])
    assert quick_cues.make(gen / 'song.wav') == 'skipped'
    assert not (pages / '_data').exists()
    manager.change('unother', ['generated/song.wav'])
    assert quick_cues.make(gen / 'song.wav') == 'written'


@pytest.mark.usefixtures('stubbed')
def test_a_song_coming_back_is_queued_once_and_asks_for_the_full_sheet(box, monkeypatch):
    pages, gen, _ = box
    _wav(gen / 'song.wav')
    (gen / 'song.mp3').write_bytes((gen / 'song.wav').read_bytes())
    queued = []
    monkeypatch.setattr(quick_cues, 'schedule', queued.append)
    quick_cues.on_song_back(gen / 'song.mp3')
    req = pages / '_data' / 'song-cues' / 'requests' / 'song.json'
    assert queued == [gen / 'song.mp3'] and req.is_file()
    assert quick_cues.make(gen / 'song.mp3') == 'written'
    req.rename(req.with_suffix('.done'))                    # the runner closed it while in "Other"
    quick_cues.on_song_back(gen / 'song.mp3')
    assert queued == [gen / 'song.mp3'] and req.is_file()   # no second quick job, full one asked again


def test_a_failed_analysis_is_not_repeated(box, monkeypatch):
    _, gen, _ = box
    (gen / 'bad.mp3').write_bytes(b'not audio')
    ran = []

    def boom(audio):
        ran.append(audio)
        raise RuntimeError('no')
    monkeypatch.setattr(quick_cues, 'make', boom)
    monkeypatch.setattr(quick_cues, '_available', True)
    for _ in range(2):
        quick_cues.schedule(gen / 'bad.mp3')
        quick_cues._queue.join()
    assert len(ran) == 1


@pytest.mark.parametrize('text, style', [
    ('upbeat funk pop, slap bass, brass', 'funk'), ('modern country rock, banjo', 'country'),
    ('a warm jazz ballad', 'jazz'), ('pop-punk anthem', 'rock'), ('slap bass and brass', None)])
def test_the_first_named_genre_wins(text, style):
    assert quick_cues.cuelib().style_from_text(text) == style


@pytest.mark.usefixtures('stubbed')
def test_the_asked_style_beats_the_guessed_genre(box):
    pages, gen, _ = box
    _wav(gen / 'song.wav')
    meta = {'song.wav': {'genre': 'Rock', 'style_prompt': 'upbeat funk pop, slap bass, brass'}}
    (gen / 'generated_metadata.json').write_text(json.dumps(meta))
    quick_cues.make(gen / 'song.wav')
    assert _sheet(pages)['style'] == 'funk' and _sheet(pages)['sources']['style'] == 'suno-style-prompt'


def test_saving_a_song_keeps_the_asked_style_and_leaves_genre_alone(box, monkeypatch):
    pytest.importorskip('flask')
    import routes.music as music_routes
    import routes.suno as suno
    pages, gen, music = box
    meta = gen / 'generated_metadata.json'
    monkeypatch.setattr(suno, 'GENERATED_MUSIC_DIR', gen)
    monkeypatch.setattr(suno, 'GENERATED_METADATA_FILE', meta)
    monkeypatch.setattr(music_routes, 'MUSIC_DIR', music)
    monkeypatch.setattr(music_routes, 'SONG_STATE_DIR', pages.parent / 'db')
    (pages.parent / 'db').mkdir()

    def saved(name, *args, **kwargs):
        suno._add_song_to_metadata(name, 'T', *args, **kwargs)
        return json.loads(meta.read_text())[name]

    a = saved('a.mp3', 'a prompt', 'modern country rock, banjo', suno_tags='other')
    assert a['style_prompt'] == 'modern country rock, banjo' and 'style' not in a
    assert a['genre'] == suno._guess_genre('modern country rock, banjo')
    assert saved('a.mp3', 'a prompt', '', suno_tags='other')['style_prompt'] == 'modern country rock, banjo'
    assert saved('b.mp3', 'a funk song', '', suno_tags='funk, slap bass')['style_prompt'] == 'funk, slap bass'
    assert 'style_prompt' not in saved('c.mp3', 'a door', 'sfx', kind='sfx')
    d = saved('d.mp3', 'more', 'Rock', suno_tags='rock', style_borrowed=True)
    assert 'style_prompt' not in d and d['genre'] == suno._guess_genre('Rock')
    assert 'style_prompt' not in saved('d.mp3', 'more', '', suno_tags='rock')    # the leg without the job


@pytest.mark.parametrize('action, body, borrowed', [
    ('_action_extend', {}, True), ('_action_extend', {'style': 'funk'}, False),
    ('_action_add_vocals', {}, True), ('_action_add_instrumental', {}, True),
    ('_action_add_instrumental', {'tags': 'funk'}, False), ('_action_replace_section', {}, True)])
def test_a_borrowed_style_is_flagged(monkeypatch, action, body, borrowed):
    pytest.importorskip('flask')
    import routes.suno as suno
    src = {'title': 't', 'style': 'Rock', 'lyrics': 'x', 'upload_url': 'https://x/y', 'task_id': 't',
           'audio_id': 'a', 'filename': 'a.mp3', 'meta': {}}
    seen = {}
    monkeypatch.setattr(suno, '_resolve_song', lambda *a: dict(src))
    monkeypatch.setattr(suno, '_submit_suno_job', lambda *a, **k: seen.update(k['job_extra']) or {})
    monkeypatch.setattr(suno, '_spend_guard', lambda *a, **k: (None, None), raising=False)
    body = dict(body, prompt='p', title='n', start_time=1, end_time=11, continueAt=30)
    with __import__('flask').Flask('t').test_request_context():
        getattr(suno, action)(lambda name: '', body)
    assert seen['style_borrowed'] is borrowed


def test_bringing_songs_back_through_the_routes_asks_for_sheets(box, monkeypatch):
    pytest.importorskip('flask')
    from flask import Flask
    import routes.music as music_routes
    pages, gen, music = box
    (pages.parent / 'db').mkdir()
    for name, value in (('MUSIC_DIR', music), ('GENERATED_MUSIC_DIR', gen), ('SONG_STATE_DIR', pages.parent / 'db')):
        monkeypatch.setattr(music_routes, name, value)
    (gen / 'song.mp3').write_bytes(b'audio')
    back = []
    monkeypatch.setattr(quick_cues, 'on_song_back', back.append)
    app = Flask('t')
    app.register_blueprint(music_routes.music_bp)
    client = app.test_client()

    def do(url='/api/music/manage', **body):
        reply = client.post(url, json=body)
        assert reply.status_code == 200, reply.get_json()
        return reply.get_json()

    do(action='other', songs=['generated/song.mp3'])
    assert back == []
    do(action='unother', songs=['generated/song.mp3'])
    assert back == [gen / 'song.mp3']
    deleted = do(action='delete', songs=['generated/song.mp3'])
    assert len(back) == 1
    do('/api/music/manage/undo', undo=deleted['undo'])
    assert back == [gen / 'song.mp3'] * 2


def test_an_upload_queues_the_name_really_used(box, monkeypatch):
    pytest.importorskip('flask')
    import io
    from flask import Flask
    import routes.music as music_routes
    pages, gen, music = box
    (pages.parent / 'db').mkdir()
    for name, value in (('MUSIC_DIR', music), ('GENERATED_MUSIC_DIR', gen), ('SONG_STATE_DIR', pages.parent / 'db')):
        monkeypatch.setattr(music_routes, name, value)
    saved = []
    monkeypatch.setattr(quick_cues, 'on_song_saved', saved.append)
    app = Flask('t')
    app.register_blueprint(music_routes.music_bp)
    for _ in range(2):
        reply = app.test_client().post('/api/music/upload', data={'file': (io.BytesIO(b'audio'), 'tune.mp3')})
        assert reply.status_code == 200
    assert saved[0] == music / 'tune.mp3' and saved[1] != saved[0] and saved[1].is_file()


# ── another song, another process ────────────────────────────────────────────

def _full(pages, name, size):
    d = pages / '_data' / 'song-cues'
    d.mkdir(parents=True, exist_ok=True)
    sheet = {'v': 1, 'slug': name, 'src_bytes': size, 'full': True}
    (d / f'cues-{name}.json').write_text(json.dumps(sheet))
    return sheet


@pytest.mark.parametrize('owner, newcomer, slug', [
    ('My_Song.mp3', 'My Song.mp3', 'My_Song'), ('My_Song.mp3', 'My_Song.wav', 'My_Song'),
    ('\u6b4c\u66f2.mp3', '\u97f3\u697d.mp3', '__')])
def test_another_song_with_the_same_slug_keeps_its_full_sheet(stubbed, owner, newcomer, slug):
    pages, gen, music = stubbed
    (gen / owner).write_bytes(b'x' * 100)
    (music / newcomer).write_bytes(b'y' * 55)
    sheet = _full(pages, slug, 100)
    assert quick_cues.make(music / newcomer) == 'skipped'
    assert _sheet(pages, slug) == sheet


@pytest.mark.usefixtures('stubbed')
def test_a_full_sheet_installed_after_the_check_stays(box, monkeypatch):
    pages, gen, _ = box
    (gen / 'song.mp3').write_bytes(b'x' * 100)
    real = quick_cues._lyric_fields
    installed = []

    def meanwhile(*args):
        real(*args)
        installed.append(_full(pages, 'song', 100))
    monkeypatch.setattr(quick_cues, '_lyric_fields', meanwhile)
    assert quick_cues.make(gen / 'song.mp3') == 'skipped'
    assert _sheet(pages) == installed[-1]


@pytest.mark.usefixtures('stubbed')
def test_a_full_sheet_is_not_overwritten_by_the_sections(box, monkeypatch):
    pages, gen, _ = box
    (gen / 'song.mp3').write_bytes(b'x' * 100)
    assert quick_cues.make(gen / 'song.mp3') == 'written'
    real = quick_cues._lyric_fields
    installed = []

    def meanwhile(*args):
        real(*args)
        installed.append(_full(pages, 'song', 100))
    monkeypatch.setattr(quick_cues, '_lyric_fields', meanwhile)
    assert quick_cues.add_sections('song.mp3') is False
    assert _sheet(pages) == installed[-1]


@pytest.mark.usefixtures('stubbed')
def test_a_new_sheet_never_lands_on_top_of_one(box, monkeypatch):
    pages, gen, _ = box
    (gen / 'song.mp3').write_bytes(b'x' * 100)
    real = os.link
    installed = []

    def link(*args, **kwargs):              # the other process wins the last instant
        installed.append(_full(pages, 'song', 100))
        return real(*args, **kwargs)
    monkeypatch.setattr(quick_cues.os, 'link', link)
    assert quick_cues.make(gen / 'song.mp3') == 'skipped'
    assert _sheet(pages) == installed[-1]
    assert [p.name for p in (pages / '_data' / 'song-cues').iterdir()] == ['cues-song.json']


def test_a_song_longer_than_the_analysis_reads_gets_no_sheet(stubbed, monkeypatch, caplog):
    np = pytest.importorskip('numpy')
    from services import quick_dsp
    monkeypatch.setattr(quick_dsp, 'decode', lambda *a, **k: np.zeros(quick_dsp.SR * 600 + 100, dtype=np.float32))
    assert quick_dsp.analyse('x') == {'too_long': True}
    pages, gen, _ = stubbed
    (gen / 'song.mp3').write_bytes(b'x')
    monkeypatch.setattr(quick_cues, '_analyse', lambda audio: {'too_long': True})
    caplog.set_level('INFO', logger='services.quick_cues')
    assert quick_cues.make(gen / 'song.mp3') == 'skipped'
    assert 'longer than' in caplog.text and not (pages / '_data').exists()


def test_a_big_sheet_has_its_energy_halved_once():
    lib = quick_cues.cuelib()
    cue = {'energy': [50] * 1200, 'sources': {}, 'leads': [], 'beats': [1000.55] * 1500}
    lib.fit_size(cue)
    assert len(cue['energy']) == 600 and cue['sources']['energy_hz'] == '1'
    cue['beats'] = [1000.55] * 1500
    lib.fit_size(cue)                       # as add_sections does to a sheet read back
    assert len(cue['energy']) == 600 and len(lib.dumps(cue)) <= lib.MAX_BYTES


def test_numpy_is_asked_for_the_way_the_analysis_runs(monkeypatch):
    monkeypatch.setattr(quick_cues, '_available', None)
    _no_numpy(monkeypatch)                  # there for the app (--user), not for `python -I`
    assert quick_cues.available() is False


def test_the_lyrics_request_does_not_wait_for_the_sections(box, monkeypatch):
    pytest.importorskip('flask')
    from flask import Flask
    import routes.suno as suno
    release = threading.Event()
    seen = []

    def slow(filename):
        release.wait(20)
        seen.append(filename)
    monkeypatch.setattr(quick_cues, 'add_sections', slow)
    reply = types.SimpleNamespace(status_code=200, text='', json=lambda: {'code': 200, 'data': {'alignedWords': []}})
    monkeypatch.setattr(suno.suno_lyrics, 'post_timestamped_lyrics', lambda *a, **k: reply)
    monkeypatch.setattr(suno.suno_lyrics, 'record_paid_result', lambda **k: None)
    monkeypatch.setattr(suno.suno_lyrics, 'log_call', lambda row: None)
    monkeypatch.setattr(suno, '_provider_receipt', lambda op: None)

    def ask():
        with Flask('t').test_request_context():
            suno._paid_timestamped_lyrics('t', 'a', {'filename': 'song.mp3'}, {})
    request = threading.Thread(target=ask, daemon=True)
    request.start()
    request.join(5)
    waited = request.is_alive()
    release.set()
    request.join(30)
    quick_cues._queue.join()
    assert not waited and seen == ['song.mp3']


def test_the_child_that_opens_a_song_gets_none_of_the_servers_keys(tmp_path, monkeypatch):
    monkeypatch.setenv('SOME_PLATFORM_KEY', 'made-up')
    spy = tmp_path / 'spy.py'
    spy.write_text('import json, os; print(json.dumps(dict(os.environ)))')
    monkeypatch.setattr(quick_cues, 'DSP', spy)
    seen = quick_cues._analyse(tmp_path / 'song.mp3')
    assert 'SOME_PLATFORM_KEY' not in seen and seen['OMP_NUM_THREADS'] == '1' and seen['PATH']

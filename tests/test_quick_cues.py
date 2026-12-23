"""services/quick_cues.py: the sheet made the moment a song arrives. Needs ffmpeg and numpy."""
import array
import importlib.util
import json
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
    monkeypatch.setattr(quick_cues, 'CANVAS_PAGES_DIR', pages)
    monkeypatch.setattr(quick_cues, 'GENERATED_MUSIC_DIR', gen)
    monkeypatch.setattr(quick_cues, 'MUSIC_DIR', music)
    monkeypatch.setattr(suno_lyrics, 'CACHE_DIR', pages / '_data' / 'singalong')
    monkeypatch.setattr(suno_lyrics, 'GENERATED_MUSIC_DIR', gen)
    return pages, gen, music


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


@needs_audio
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


@needs_audio
def test_a_stale_heavy_sheet_is_set_aside_not_lost(box):
    pages, _, music = box
    _wav(music / 'song.wav')
    d = pages / '_data' / 'song-cues'
    d.mkdir(parents=True)
    (d / 'cues-song.json').write_text(json.dumps({'v': 1, 'src_bytes': 7}))
    assert quick_cues.make(music / 'song.wav') == 'written'
    assert len(list(d.glob('cues-song.json.stale-*.old'))) == 1


@needs_audio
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


@needs_audio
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


def test_without_numpy_the_step_is_off_with_one_line_and_songs_are_untouched(box, monkeypatch, caplog):
    pages, gen, _ = box
    (gen / 'song.wav').write_bytes(b'audio')
    monkeypatch.setattr(importlib.util, 'find_spec', lambda n, *a: None if n == 'numpy' else _REAL_FIND_SPEC(n, *a))
    for _ in range(3):
        then = quick_cues.on_song_saved(gen / 'song.wav')
        assert then() is False
    assert quick_cues.make(gen / 'song.wav') == 'skipped'
    assert caplog.text.count('numpy is not installed') == 1
    assert (gen / 'song.wav').read_bytes() == b'audio' and not (pages / '_data').exists()


def test_the_app_modules_never_import_numpy():
    for name in ('quick_cues.py', 'song_cues.py', 'suno_lyrics.py'):
        text = (quick_cues.DSP.parent / name).read_text()
        assert 'import numpy' not in text and 'import quick_dsp' not in text


@needs_audio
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


@needs_audio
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


@needs_audio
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


@needs_audio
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
    body = dict(body, prompt='p', title='n', start_time=1, end_time=9, continueAt=30)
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

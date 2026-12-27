"""canvas-shared/song-kit.js: its logic (tests/js/song-kit.test.js) and its match with the real song_kit answer."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from services import suno_lyrics
from tests.test_suno_full_api import env, song  # noqa: F401  (env is a fixture)

ROOT = Path(__file__).resolve().parent.parent


def node(*args):
    if not shutil.which('node'):
        if os.environ.get('CI'):
            pytest.fail('node is needed for this test on CI')
        pytest.skip('node not installed')
    return subprocess.run(['node', *args], cwd=ROOT, capture_output=True, text=True, timeout=120)


def test_the_script():
    done = node('tests/js/song-kit.test.js')
    assert done.returncode == 0, done.stdout + done.stderr


def test_prices_and_parts_of_the_real_answer(env):  # noqa: F811
    song(env)
    real = env.call('song_kit', filename='one.mp3')
    done = node('-e', """
const SongKit = require('./canvas-shared/song-kit.js');
global.fetch = async () => ({ json: async () => JSON.parse(process.argv[1]) });
SongKit.load('one.mp3').then(k => console.log([k.ok, k.price('stems').label, k.price('stems_all').label,
  k.price('lyrics').label, k.price('midi').label, k.price('cover_image').label, k.price('wav').label, k.stems, k.cue, k.lyrics, k.has('stems')].join('|')));
""", __import__('json').dumps(real))
    assert done.stdout.strip() == 'true|10 credits|50 credits|0.5 credits|free|free|paid||||false', done.stdout + done.stderr


@pytest.mark.parametrize('source,words,listed', [('manual', False, True), ('estimated', False, True), ('aligned', False, True),
                                                 ('lrc', False, True), ('suno', False, False), ('manual', True, False)])
def test_saved_lines_without_word_timing_are_listed_as_missing(env, source, words, listed):  # noqa: F811
    song(env)
    path = suno_lyrics.cache_path('one.mp3')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'source': source, 'offset': 0, 'lines': [{'t0': 1, 't1': 2, 'words': []}]}))
    if words:
        suno_lyrics.save_aligned('srcaudio', 'srctask', [{'word': 'a', 'startS': 1, 'endS': 2}], 'one.mp3')
    real = env.call('song_kit', filename='one.mp3')
    assert ('lyrics' in [m['part'] for m in real['missing']]) is listed
    done = node('-e', """
const SongKit = require('./canvas-shared/song-kit.js');
global.fetch = async () => ({ json: async () => JSON.parse(process.argv[1]) });
SongKit.load('one.mp3').then(k => console.log([k.has('lyrics'), k.has('words'), (k.price('words') || {}).label].join('|')));
""", json.dumps(real))
    want = f"true|{str(words).lower()}|{'free' if words else '0.5 credits' if listed else ''}"
    assert done.stdout.strip() == want, done.stdout + done.stderr
    assert not env.stub.sent

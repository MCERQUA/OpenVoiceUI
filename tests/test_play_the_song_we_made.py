"""
"Play the song we made" — the [Available tracks] text names the newest
generated song, and the instructions tell the assistant to play it.

Behavioural: real files in tmp_path with different file times, read through
the real routes.music.get_music_files and the real
routes.conversation._cached_music_names cache. No network, no song is made.

The sealed test place holds only this job's files, so unrelated service /
flask imports are stubbed — but only when the real module cannot be
imported (in a full checkout the real modules win). routes.conversation and
routes.music themselves are always imported for real.
"""

import importlib
import os
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SENTENCE = (
    'For "the song we made", "my song", "the new song" or "the new one", '
    "use [MUSIC_PLAY:<title of the newest generated song>] "
    '(the title after "Newest generated song:"), or the title the user named; '
    "when a tag stands behind the newest song, use that tag as it is; "
    "never use a bare [MUSIC_PLAY] for that; "
    "if a note says that song is not ready yet, say so and play nothing."
)


# ---------------------------------------------------------------------------
# Stubs for unrelated imports (only used when the real module is absent)
# ---------------------------------------------------------------------------

class _Dummy:
    """Callable, attribute-y stand-in. As a decorator it passes the function through."""

    def __init__(self, *args, **kwargs):
        pass

    def __call__(self, *args, **kwargs):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return _Dummy()

    def __getattr__(self, name):
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        return _Dummy()

    def __getitem__(self, key):
        return _Dummy()

    def __iter__(self):
        return iter(())


class _StubModule(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return _Dummy()


def _install_stub(name, overrides=None):
    if name in sys.modules:
        return sys.modules[name]
    parts = name.split('.')
    parent = None
    for i in range(1, len(parts)):
        prefix = '.'.join(parts[:i])
        if prefix not in sys.modules:
            _install_stub(prefix)
        parent = sys.modules[prefix]
    module = _StubModule(name)
    sys.modules[name] = module
    if parent is not None:
        setattr(parent, parts[-1], module)
    for key, value in (overrides or {}).items():
        setattr(module, key, value)
    return module


def _try_import_or_stub(name, overrides=None):
    if name in sys.modules:
        return sys.modules[name]
    try:
        return importlib.import_module(name)
    except Exception:  # noqa: BLE001 - absent in the sealed place: stub it
        return _install_stub(name, overrides)


class _StubSongManager:
    def __init__(self, *args, **kwargs):
        pass

    def hidden(self):
        return []

    def all_items(self):
        return []

    def playlist_items(self, *args, **kwargs):
        return []


def _ensure_stubs(tmp_path):
    _try_import_or_stub('flask')
    _try_import_or_stub('routes.static_files')
    _try_import_or_stub('routes.canvas')
    _try_import_or_stub('routes.transcripts')
    _try_import_or_stub('services.spoken_privacy')
    _try_import_or_stub('services.gateway_manager')
    _try_import_or_stub('services.gateways.compat')
    _try_import_or_stub('services.interim_status')
    _try_import_or_stub('services.tts')
    _try_import_or_stub('services.voice_markup')
    _try_import_or_stub('tts_providers')
    _try_import_or_stub('services.events_file', {'EVENTS_PATH': 'events.jsonl'})
    _try_import_or_stub('services.safe_open')
    _try_import_or_stub('services')
    _try_import_or_stub('services.own_words')
    _try_import_or_stub('services.push_turn_hold')
    _try_import_or_stub('services.quick_cues')
    _try_import_or_stub('services.paths', {
        'DB_PATH': tmp_path / 'db.sqlite',
        'MUSIC_DIR': tmp_path / 'library',
        'GENERATED_MUSIC_DIR': tmp_path / 'generated',
        'UPLOADS_DIR': tmp_path / 'uploads',
        'VOICE_SESSION_FILE': tmp_path / 'voice-session.txt',
    })
    _try_import_or_stub('services.song_cues', {
        'existing': lambda: {},
        'fields': lambda *args, **kwargs: {},
    })
    _try_import_or_stub('services.song_manager', {
        'SongManager': _StubSongManager,
        'ManagerError': type('ManagerError', (Exception,), {}),
    })


# ---------------------------------------------------------------------------
# Fixture: real conversation + music modules, all folders inside tmp_path
# ---------------------------------------------------------------------------

@pytest.fixture()
def loaded(tmp_path, monkeypatch):
    _ensure_stubs(tmp_path)
    import routes.conversation as conv
    import routes.music as music

    library = tmp_path / 'library'
    generated = tmp_path / 'generated'
    library.mkdir(parents=True, exist_ok=True)
    generated.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(music, 'MUSIC_DIR', library)
    monkeypatch.setattr(music, 'GENERATED_MUSIC_DIR', generated)
    monkeypatch.setattr(music, 'DB_PATH', tmp_path / 'db.sqlite')
    if hasattr(music, 'SONG_STATE_DIR'):
        monkeypatch.setattr(music, 'SONG_STATE_DIR', tmp_path)
    conv._music_names_cache.clear()
    return conv, music


def _write_track(folder, filename, mtime):
    path = folder / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'')
    os.utime(path, (mtime, mtime))
    return path


def _available(conv):
    fn = getattr(conv, '_available_tracks_text', None)
    if fn is None:
        pytest.fail(
            '_available_tracks_text is missing: the [Available tracks] text is '
            'still built inline and never names the newest generated song, so '
            '"play the song we made" can only guess')
    return fn()


def _refresh(conv):
    # The 10s name cache would otherwise keep the pre-change file times.
    conv._music_names_cache.clear()


# ---------------------------------------------------------------------------
# The newest generated song is named, by file time
# ---------------------------------------------------------------------------

def test_newest_generated_song_is_named(loaded, tmp_path):
    conv, _music = loaded
    _write_track(tmp_path / 'generated', 'Older Song.mp3', 1000.0)
    _write_track(tmp_path / 'generated', 'Newer Song.mp3', 2000.0)

    text = _available(conv)

    assert 'Generated (2):' in text
    assert 'Newest generated song: Newer Song' in text
    assert 'Newest generated song: Older Song' not in text


def test_after_file_time_changes_the_other_song_is_named(loaded, tmp_path):
    conv, _music = loaded
    older = _write_track(tmp_path / 'generated', 'Older Song.mp3', 1000.0)
    _write_track(tmp_path / 'generated', 'Newer Song.mp3', 2000.0)
    assert 'Newest generated song: Newer Song' in _available(conv)

    os.utime(older, (3000.0, 3000.0))
    _refresh(conv)

    text = _available(conv)
    assert 'Newest generated song: Older Song' in text
    assert 'Newest generated song: Newer Song' not in text


def test_a_song_that_lands_inside_the_cache_time_is_named_at_once(loaded, tmp_path):
    """The list may be 10 seconds old; the newest song may not, and it is the one of the Latest line."""
    conv, music = loaded
    _write_track(tmp_path / 'generated', 'Old Song.mp3', 1000.0)
    assert 'Newest generated song: Old Song' in _available(conv)

    _write_track(tmp_path / 'generated', 'Brand New Song.mp3', 2000.0)

    assert 'Newest generated song: Brand New Song' in _available(conv)
    assert music.get_latest_generated_track()['title'] == 'Brand New Song'


def test_the_very_first_song_is_named_inside_the_cache_time(loaded, tmp_path):
    conv, _music = loaded
    assert _available(conv) == ''
    _write_track(tmp_path / 'generated', 'First Song.mp3', 1000.0)
    assert 'Newest generated song: First Song' in _available(conv)


def test_without_generated_songs_nothing_is_named(loaded, tmp_path):
    conv, _music = loaded
    _write_track(tmp_path / 'library', 'Library Song.mp3', 1000.0)

    text = _available(conv)

    assert 'Library (1): Library Song' in text
    assert 'Newest generated song' not in text

    (tmp_path / 'library' / 'Library Song.mp3').unlink()
    _refresh(conv)
    # No tracks at all: no [Available tracks] text at all.
    assert _available(conv) == ''


def test_uploaded_library_track_newer_than_all_generated_is_never_named(loaded, tmp_path):
    conv, _music = loaded
    _write_track(tmp_path / 'generated', 'Older Song.mp3', 1000.0)
    _write_track(tmp_path / 'generated', 'Newer Song.mp3', 2000.0)
    _write_track(tmp_path / 'library', 'Uploaded Upload.mp3', 9999.0)

    text = _available(conv)

    assert 'Newest generated song: Newer Song' in text
    assert 'Newest generated song: Uploaded Upload' not in text


def test_newest_title_uses_the_same_cleaned_form_as_the_list(loaded, tmp_path):
    conv, _music = loaded
    _write_track(tmp_path / 'generated', 'Older Song.mp3', 1000.0)
    _write_track(tmp_path / 'generated', 'Bad] Song.mp3', 2000.0)

    text = _available(conv)

    # _tag_name turns the lone ']' into ')' in the list; the newest naming
    # must use that same cleaned form, not the raw file stem.
    assert 'Generated (2):' in text
    assert 'Newest generated song: Bad) Song' in text
    assert 'Newest generated song: Bad] Song' not in text


# ---------------------------------------------------------------------------
# The instruction sentence, in both instruction sources
# ---------------------------------------------------------------------------

def test_instruction_sentence_in_fallback_instructions(loaded):
    conv, _music = loaded
    assert SENTENCE in conv._VOICE_INSTRUCTIONS


def test_instruction_sentence_in_prompt_file():
    text = (ROOT / 'prompts' / 'voice-system-prompt.md').read_text(encoding='utf-8')
    assert SENTENCE in text


# ---------------------------------------------------------------------------
# The newest song is given by file name when the title does not lead back
# to exactly that file (decided by the real routes.music._named_song)
# ---------------------------------------------------------------------------

def _set_metadata(monkeypatch, music, *, library=None, generated=None):
    """Titles live in metadata in the real app; the sealed place's Anchored
    stub cannot read the JSON files, so patch the loaders instead. The real
    _folder_tracks / get_latest_generated_track then use these titles."""
    if library is not None:
        monkeypatch.setattr(music, 'load_music_metadata', lambda: library)
    if generated is not None:
        monkeypatch.setattr(music, 'load_generated_music_metadata', lambda: generated)


def test_library_track_with_same_title_and_newer_time_gets_file_tag(loaded, tmp_path, monkeypatch):
    conv, music = loaded
    _write_track(tmp_path / 'generated', 'made.mp3', 2000.0)
    _write_track(tmp_path / 'library', 'library-made.mp3', 3000.0)
    _set_metadata(monkeypatch, music,
                  library={'library-made.mp3': {'title': 'Made Song'}},
                  generated={'made.mp3': {'title': 'Made Song'}})

    text = _available(conv)

    # The title alone resolves to the newer library track, so the line
    # gives the generated file's tag instead.
    assert 'Newest generated song: Made Song (play it with [MUSIC_PLAY:made.mp3])' in text


def test_tag_like_title_gets_file_tag(loaded, tmp_path, monkeypatch):
    conv, music = loaded
    _write_track(tmp_path / 'generated', 'beginning.mp3', 2000.0)
    _set_metadata(monkeypatch, music,
                  library={},
                  generated={'beginning.mp3': {'title': '[INTRO: The Beginning]'}})

    text = _available(conv)

    # _tag_name cleans the title to "(INTRO: The Beginning)", which
    # _named_song matches against nothing, so the file tag is given.
    assert ('Newest generated song: (INTRO: The Beginning) '
            '(play it with [MUSIC_PLAY:beginning.mp3])') in text


def test_same_title_within_generated_folder_keeps_plain_line(loaded, tmp_path, monkeypatch):
    conv, music = loaded
    _write_track(tmp_path / 'generated', 'first.mp3', 1000.0)
    _write_track(tmp_path / 'generated', 'second.mp3', 2000.0)
    _set_metadata(monkeypatch, music,
                  library={},
                  generated={'first.mp3': {'title': 'Made Song'},
                             'second.mp3': {'title': 'Made Song'}})

    text = _available(conv)

    # _named_song picks the newest of the two by file time, which is
    # exactly the newest generated song, so the line stays as it is.
    assert 'Newest generated song: Made Song' in text
    assert '(play it with' not in text


def test_normal_title_keeps_plain_line(loaded, tmp_path):
    conv, _music = loaded
    _write_track(tmp_path / 'generated', 'Older Song.mp3', 1000.0)
    _write_track(tmp_path / 'generated', 'Newer Song.mp3', 2000.0)
    _write_track(tmp_path / 'library', 'Library Song.mp3', 9999.0)

    text = _available(conv)

    assert 'Newest generated song: Newer Song' in text
    assert '(play it with' not in text


def test_lookup_raising_keeps_plain_line(loaded, tmp_path, monkeypatch):
    conv, music = loaded
    _write_track(tmp_path / 'generated', 'Newer Song.mp3', 2000.0)

    def _raising(*args, **kwargs):
        raise RuntimeError('lookup failed')

    monkeypatch.setattr(music, '_named_song', _raising)

    text = _available(conv)

    assert 'Newest generated song: Newer Song' in text
    assert '(play it with' not in text

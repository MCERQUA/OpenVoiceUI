"""A quick cue sheet (schema v1, tools/song-cues) for a song the moment it is saved or uploaded.

Tempo, beats, energy and accents come from services/quick_dsp.py (ffmpeg + numpy); sections come from the
lyric [Verse]/[Chorus] marks timed by the word timings. It does not separate instruments, so it names no
lead. An uncertain tempo is left out: the character then listens live, which beats a wrong beat.

A sheet made here says "made_by": "quick". A sheet of the heavy job (no such mark) is never overwritten.
One song at a time, in a niced subprocess with a time limit; nothing here delays or fails a song.
"""
import importlib.util
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from services import song_cues, suno_lyrics
from services.paths import APP_ROOT, CANVAS_PAGES_DIR, DB_PATH, GENERATED_MUSIC_DIR, MUSIC_DIR
from services.safe_open import Anchored, open_dir_beneath
from services.safe_proc import minimal_env
from services.song_manager import AUDIO_EXTENSIONS, SongManager

logger = logging.getLogger(__name__)

DSP = Path(__file__).with_name('quick_dsp.py')
TIME_LIMIT_S = 180
MARK = 'quick'

_queue: queue.Queue = queue.Queue(maxsize=200)
_queued: set = set()
_tried: set = set()            # audio that failed: not tried again while the app runs
_guard = threading.Lock()      # the queue bookkeeping
_write = threading.Lock()      # every read-then-write of a sheet
_worker = None
_cuelib = None
_available = None


def cuelib():
    global _cuelib
    if _cuelib is None:
        spec = importlib.util.spec_from_file_location('song_cuelib', APP_ROOT / 'tools' / 'song-cues' / 'cuelib.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _cuelib = module
    return _cuelib


def _sheet_path(filename: str) -> Path:
    return song_cues.CUES_DIR / f'cues-{song_cues.slugify(filename)}.json'


def _read_json(root, path, limit=8 * 1024 * 1024) -> dict:
    """A JSON object from an agent-writable folder, read no-follow. {} when absent or bad."""
    try:
        if not path.is_file():
            return {}
        value = json.loads(Anchored(root, path).read_bytes(max_bytes=limit))
        return value if isinstance(value, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _another_owns(path: Path, audio: Path, owned) -> bool:
    """Different names can make one slug ("My Song", "My_Song", names with no Latin letters)."""
    for folder in (GENERATED_MUSIC_DIR, MUSIC_DIR):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if (os.path.splitext(entry.name)[1].lower() in AUDIO_EXTENSIONS and Path(entry.path) != audio
                            and _sheet_path(entry.name) == path and entry.is_file(follow_symlinks=False)
                            and entry.stat(follow_symlinks=False).st_size == owned):
                        return True
        except FileNotFoundError:
            continue
    return False


def _may_write(path: Path, audio: Path, size: int) -> bool:
    """False when the sheet there is already good, or belongs to another song of the same name."""
    if not path.exists():
        return True
    old = _read_json(CANVAS_PAGES_DIR, path)
    if not old:
        return False                      # unreadable: not ours to replace
    owned = old.get('src_bytes')
    if owned == size:
        return False
    if owned is not None and _another_owns(path, audio, owned):
        return False
    # a sheet with no size is the heavy job's and stays; a stale one (name reused) is set aside below
    return old.get('made_by') == MARK or owned is not None


def _song_facts(audio: Path):
    """-> (metadata, word timing, lyrics text)."""
    meta = {}
    if audio.parent == GENERATED_MUSIC_DIR:
        meta = _read_json(GENERATED_MUSIC_DIR, GENERATED_MUSIC_DIR / 'generated_metadata.json').get(audio.name) or {}
    timing = {}
    if audio.parent == GENERATED_MUSIC_DIR:
        root = suno_lyrics.CACHE_DIR.parent.parent
        timing = _read_json(root, suno_lyrics.cache_path(audio.name))
    return meta, timing, str(meta.get('lyrics') or '')


def _lyric_fields(cue: dict, audio: Path, energy_2hz: list) -> None:
    """Fill what the lyrics tell: sections, and whether somebody sings."""
    lib = cuelib()
    meta, timing, lyrics = _song_facts(audio)
    sections = lib.lyric_sections(lyrics, timing, cue['duration'])
    if sections:
        sections = lib.section_energy(lib.add_build(sections, energy_2hz), energy_2hz)
    cue['sections'] = sections
    cue['sources']['sections'] = 'lyrics+word-timings' if sections else 'none'
    instrumental = (suno_lyrics.is_instrumental_lyrics(lyrics) or bool(meta.get('instrumental'))
                    or (audio.parent == GENERATED_MUSIC_DIR and suno_lyrics.known_instrumental(audio.name)))
    # a yes/no flag, not a measured share: the character opens his mouth from 0.4 up
    if instrumental:
        cue['instruments'] = {'vocals': 0.0}
    elif lib.timed_words(timing) or any(b['tokens'] for b in lib.parse_lyrics(lyrics)):
        cue['instruments'] = {'vocals': 0.6}
    else:
        cue['instruments'] = {}


def _make_cue(audio: Path, found: dict) -> dict:
    lib = cuelib()
    duration = found['duration']
    beats = [round(b, 2) for b in found['beats'] if 0 <= b <= duration]
    if not found['certain'] or len(beats) < 8:
        beats = []
    bpm, conf, _ = lib.beat_stats(beats, [])
    energy = lib.normalise_energy(found['mix'])
    meta = _song_facts(audio)[0]
    style, style_src = lib.pick_style(meta.get('style_prompt') or meta.get('style'), meta.get('genre'))
    cue = {'v': 1, 'slug': song_cues.slugify(audio.name), 'duration': duration, 'bpm': bpm, 'bpm_conf': conf,
           'beat0': beats[0] if beats else None, 'beats': beats,
           'downbeat': found['downbeat'] if beats else None, 'style': style, 'instruments': {},
           'energy': energy, 'sections': [], 'leads': [], 'hits': lib.find_hits(energy, found['onset']),
           'sources': {'beats': 'quick onset tracker' if beats else 'none', 'style': style_src},
           'made_by': MARK}
    return cue


def _save(path: Path, cue: dict, may_replace) -> bool:
    """Put the sheet in place. The hourly job installs sheets from another process: a sheet that is there
    is replaced only if may_replace() still says so, and a new one never lands on top of one."""
    data = cuelib().dumps(cue).encode()
    dfd = open_dir_beneath(CANVAS_PAGES_DIR, path.parent.relative_to(CANVAS_PAGES_DIR).as_posix(), create=True)
    tmp = f'.{path.name}.{uuid.uuid4().hex[:8]}.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(tmp, flags, 0o644, dir_fd=dfd), 'wb') as out:
            os.fchmod(out.fileno(), 0o644)
            out.write(data)
        try:
            os.stat(path.name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            try:
                os.link(tmp, path.name, src_dir_fd=dfd, dst_dir_fd=dfd)
            except FileExistsError:
                return False
            except OSError:                 # storage without hard links: exclusive create instead
                try:
                    with os.fdopen(os.open(path.name, flags, 0o644, dir_fd=dfd), 'wb') as out:
                        out.write(data)
                except FileExistsError:
                    return False
            return True
        if not may_replace():
            return False
        os.replace(tmp, path.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        return True
    finally:
        try:
            os.unlink(tmp, dir_fd=dfd)      # our own temporary file, if it is still there
        except OSError:
            pass
        os.close(dfd)


def _analyse(audio: Path) -> dict:
    cmd = ['nice', '-n', '15', sys.executable, '-I', str(DSP), str(audio)]
    # a media file from outside is decoded here: the child gets none of the server's keys
    env = minimal_env({'OMP_NUM_THREADS': '1', 'OPENBLAS_NUM_THREADS': '1'})
    done = subprocess.run(cmd, capture_output=True, timeout=TIME_LIMIT_S, env=env)
    if done.returncode:
        raise RuntimeError(done.stderr.decode(errors='replace').strip()[-200:])
    return json.loads(done.stdout)


def available() -> bool:
    """numpy is not in every app image. Without it the quick step is off, with one log line."""
    global _available
    if _available is None:
        # as the analysis runs (-I): a `pip install --user` numpy would not be seen there
        try:
            done = subprocess.run([sys.executable, '-I', '-c', 'import numpy'],
                                  capture_output=True, timeout=120, env=minimal_env())
        except (OSError, subprocess.TimeoutExpired):
            return False                  # not an answer: ask again next time
        _available = done.returncode == 0
        if not _available:
            logger.warning('quick cues: off, numpy is not installed (songs are not affected)')
    return _available


def _shelved(audio: Path) -> bool:
    """A deleted song, or one the person put in "Other", gets no sheet."""
    if not audio.is_file():
        return True                       # delete renames the file
    try:
        source = 'generated' if audio.parent == GENERATED_MUSIC_DIR else 'library'
        return (source, audio.name) in SongManager(MUSIC_DIR, GENERATED_MUSIC_DIR, DB_PATH.parent).hidden()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f'quick cues: cannot read the song lists: {exc}')
        return False


def _ask_for_full_sheet(audio: Path) -> None:
    """The heavy job reads generated_music/*.mp3 only; a quick sheet must not stop it."""
    if audio.parent == GENERATED_MUSIC_DIR and audio.suffix.lower() == '.mp3' \
            and not (song_cues.REQUESTS_DIR / f'{song_cues.slugify(audio.name)}.json').exists():
        song_cues.request(audio.name, audio)


def on_song_saved(audio_path, kind: str = 'song'):
    """THE hook for every place that saves or uploads a song. Never raises.

    -> a function to call once the word timings are there (None when there is nothing to do)."""
    if kind == 'sfx':
        return None
    schedule(audio_path)
    name = Path(audio_path).name
    return lambda: add_sections(name)


def on_song_back(audio_path) -> None:
    """A song came back out of "Other" or Deleted: ask for what it has not got. Never raises."""
    try:
        audio = Path(audio_path)
        _ask_for_full_sheet(audio)        # refused by request() when a full sheet is there
        if _may_write(_sheet_path(audio.name), audio, audio.stat().st_size):
            schedule(audio)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f'quick cues: returned song not queued: {exc}')


def make(audio) -> str:
    """Build the sheet for one audio file now. -> written | skipped | invalid"""
    audio = Path(audio)
    if not available() or _shelved(audio):
        return 'skipped'
    size = audio.stat().st_size
    path = _sheet_path(audio.name)
    if not song_cues.slugify(audio.name) or not _may_write(path, audio, size):
        return 'skipped'
    found = _analyse(audio)
    if found.get('too_long'):
        logger.info(f'quick cues: {audio.name} is longer than the analysis reads, no sheet')
        return 'skipped'
    if _shelved(audio) or audio.stat().st_size != size:
        return 'skipped'                  # deleted or put in "Other" meanwhile, or still being written
    cue = _make_cue(audio, found)
    cue['src_bytes'] = size
    with _write:
        # meanwhile the heavy job may have installed a sheet
        if not audio.is_file() or not _may_write(path, audio, size):
            return 'skipped'
        _lyric_fields(cue, audio, cue['energy'])
        cue = cuelib().fit_size(cue)
        problems = cuelib().validate(cue)
        if problems:
            logger.warning(f'quick cues: {audio.name} not written, invalid: {problems}')
            return 'invalid'
        if path.exists() and _read_json(CANVAS_PAGES_DIR, path).get('made_by') != MARK:
            if not _may_write(path, audio, size):
                return 'skipped'
            os.replace(path, path.with_name(f'{path.name}.stale-{time.time_ns()}.old'))
        if not _save(path, cue, lambda: _may_write(path, audio, size)):
            return 'skipped'
    _ask_for_full_sheet(audio)
    return 'written'


def add_sections(filename: str) -> bool:
    """The word timings arrived after the sheet: put the sections into a quick sheet. Never raises."""
    try:
        audio = GENERATED_MUSIC_DIR / filename
        path = _sheet_path(filename)
        with _write:
            cue = _read_json(CANVAS_PAGES_DIR, path)
            if cue.get('made_by') != MARK or not audio.is_file() or cue.get('src_bytes') != audio.stat().st_size:
                return False
            energy = cue['energy']
            if cue['sources'].get('energy_hz') == '1':
                energy = [e for e in energy for _ in (0, 1)]
            _lyric_fields(cue, audio, energy)
            cue = cuelib().fit_size(cue)
            if cuelib().validate(cue):
                return False

            def still_quick():
                now = _read_json(CANVAS_PAGES_DIR, path)
                return now.get('made_by') == MARK and now.get('src_bytes') == cue['src_bytes']
            return _save(path, cue, still_quick)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f'quick cues: sections for {filename} not added: {exc}')
        return False


def _work() -> None:
    while True:
        item = _queue.get()
        job, audio = item
        try:
            if job == 'sections':
                add_sections(Path(audio).name)
                continue
            key = (audio, os.path.getsize(audio))
            if key in _tried:
                continue
            try:
                result = make(audio)
            except Exception:
                _tried.add(key)
                raise
            logger.info(f'quick cues: {Path(audio).name} -> {result}')
        except Exception as exc:  # noqa: BLE001
            logger.warning(f'quick cues: {Path(audio).name} failed: {type(exc).__name__}: {exc}')
        finally:
            with _guard:
                _queued.discard(item)
            _queue.task_done()


def _enqueue(job: str, audio_path) -> bool:
    """Never raises: song delivery must not notice this."""
    global _worker
    try:
        if _available is False:           # found out by the worker; asking here would cost a process
            return False
        item = (job, str(audio_path))
        with _guard:
            if item in _queued:
                return False
            _queue.put_nowait(item)
            _queued.add(item)
            if _worker is None or not _worker.is_alive():
                _worker = threading.Thread(target=_work, name='quick-cues', daemon=True)
                _worker.start()
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(f'quick cues: not queued: {exc}')
        return False


def schedule(audio_path) -> bool:
    """Queue one song and return at once."""
    return _enqueue('sheet', audio_path)


def schedule_sections(filename: str) -> bool:
    """add_sections() for a request thread: it must not wait for the worker's lock."""
    return _enqueue('sections', GENERATED_MUSIC_DIR / filename)

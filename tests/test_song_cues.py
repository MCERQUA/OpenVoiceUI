"""Cue sheets: pure logic (tools/song-cues/cuelib.py), the request record and the API fields."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "song-cues"))
import cuelib  # noqa: E402
import make_cues  # noqa: E402
from services import song_cues  # noqa: E402


def timing(lines, source="suno"):
    return {"source": source, "offset": 0, "lines": [
        {"words": [{"w": w, "t0": t + i * 0.4, "t1": t + i * 0.4 + 0.3} for i, w in enumerate(txt.split())]}
        for t, txt in lines]}


LYRICS = """[Intro - lone guitar]
[Verse 1]
walking down the dusty road tonight
[Call]
nobody knows the name I carry
[Hook - chant, gang vocals]
spin that wheel and roll it home
[Instrumental - guitar solo]
[Outro]
so long my friend goodbye"""
TIMED = timing([(8, "[Verse] walking down the dusty road tonight"), (14, "nobody knows the name I carry"),
                (20, "spin that wheel and roll it home"), (48, "so long my friend goodbye")])


@pytest.mark.parametrize("name", ["a b (1).mp3", "Don't Stop.MP3", "x" * 120 + ".wav", "plain-song_2.mp3", "a.b.c.mp3"])
def test_slug_rule_is_the_same_in_both_copies(name):
    slug = cuelib.slugify(name)
    assert slug == song_cues.slugify(name)
    assert len(slug) <= 80 and all(c.isascii() and (c.isalnum() or c in "-_") for c in slug)


def test_slug_values():
    assert cuelib.slugify("a b (1).mp3") == "a_b__1_"


def test_sections_follow_markers_and_word_times():
    sec = cuelib.lyric_sections(LYRICS, TIMED, 60.0)
    got = {s["kind"]: s for s in sec}
    assert [s["kind"] for s in sec] == ["intro", "verse", "hook", "solo", "outro"]
    assert got["verse"]["t0"] == pytest.approx(8, abs=0.5)
    assert got["hook"]["t0"] == pytest.approx(20, abs=0.5)
    assert got["outro"]["t0"] == pytest.approx(48, abs=0.5)
    assert got["solo"]["t1"] == got["outro"]["t0"]


@pytest.mark.parametrize("bad", [
    None, {}, timing([(8, "walking down the dusty road tonight")], source="estimated"),
])
def test_no_real_timings_means_no_lyric_sections(bad):
    assert cuelib.lyric_sections(LYRICS, bad, 60.0) == []


def test_wrong_songs_timings_are_not_forced_onto_the_markers():
    other = timing([(5, "completely different words about some other thing entirely")])
    assert [s for s in cuelib.lyric_sections(LYRICS, other, 60.0) if s["kind"] in ("verse", "hook")] == []


def test_audio_sections_do_not_guess_verse_or_hook():
    energy, vocal = [60] * 120, [0.0] * 20 + [0.6] * 80 + [0.0] * 20
    sec = cuelib.audio_sections([10, 30, 50], 60.0, energy, vocal)
    assert [s["kind"] for s in sec] == ["intro", None, None, "outro"]


def test_build_needs_a_real_rise():
    def base():
        return [{"t0": 0, "t1": 30, "kind": "verse", "src": "lyrics"},
                {"t0": 30, "t1": 60, "kind": "hook", "src": "lyrics"}]
    rising = [20] * 28 + list(range(20, 84, 2)) + [90] * 60
    out = cuelib.add_build(base(), rising)
    assert [s["kind"] for s in out] == ["verse", "build", "hook"] and out[1]["t1"] == 30
    assert [s["kind"] for s in cuelib.add_build(base(), [70] * 120)] == ["verse", "hook"]


def ratios(**k):
    n = 40
    return {s: [k.get(s, 0.1)] * n for s in ("guitar", "drums", "piano", "bass", "other", "vocals")}


def test_guitar_lead_only_when_voice_is_out_of_the_way():
    assert [x["inst"] for x in cuelib.find_leads(ratios(guitar=0.8, vocals=0.0))] == ["guitar"]
    assert cuelib.find_leads(ratios(guitar=0.8, vocals=0.6)) == []
    assert cuelib.find_leads(ratios(drums=0.6, bass=0.5, vocals=0.0)) == []  # a plain beat leads nothing


def test_unnamed_other_stem_is_dropped():
    r = ratios(other=0.9, vocals=0.0)
    assert cuelib.find_leads(r) == []
    assert cuelib.find_leads(r, lambda a, b: "horns")[0]["inst"] == "horns"


def test_beat_stats():
    beats = [i * 0.5 for i in range(32)]
    assert cuelib.beat_stats(beats, beats[2::4]) == (120.0, 1.0, 2)
    assert cuelib.beat_stats(beats, [beats[0], beats[5], beats[10], beats[15]])[2] is None
    assert cuelib.beat_stats([1.0], []) == (None, 0.0, None)


def test_style():
    assert cuelib.pick_style("pop punk jingle, fast guitars", "Jazz") == ("rock", "suno-style-prompt")
    assert cuelib.pick_style("laid-back hip hop jingle", None)[0] == "hiphop"
    assert cuelib.pick_style(None, "Unknown") == (None, "unknown")


def good_cue():
    return {"v": 1, "slug": "s", "duration": 10.0, "bpm": 120.0, "bpm_conf": 0.9, "beat0": 0.5,
            "beats": [0.5, 1.0], "downbeat": None, "style": None, "instruments": {"guitar": 0.2},
            "energy": [0, 50, 100], "sections": [{"t0": 0, "t1": 10, "kind": None, "energy": 0.5, "src": "audio"}],
            "leads": [{"t0": 1, "t1": 4, "inst": "guitar", "conf": 0.5}], "hits": [2.0],
            "sources": {"beats": "beat_this"}}


def test_schema_accepts_good():
    assert cuelib.validate(good_cue()) == []


@pytest.mark.parametrize("key,value", [
    ("style", "polka"), ("beats", [5.0, 1.0]), ("energy", [101]), ("downbeat", 4), ("slug", "../x"),
    ("sections", [{"t0": 5, "t1": 4, "kind": "hook", "energy": 1, "src": "lyrics"}]),
    ("sections", [{"t0": 0, "t1": 4, "kind": "hook", "energy": 1, "src": "lyrics", "text": "secret words"}]),
    ("leads", [{"t0": 1, "t1": 2, "inst": "kazoo", "conf": 1}]),
    ("sources", {"style": "a whole style prompt pasted in here, which must never happen"}),
])
def test_schema_rejects_bad(key, value):
    assert cuelib.validate(dict(good_cue(), **{key: value}))


def test_schema_rejects_extra_top_key():
    assert cuelib.validate(dict(good_cue(), lyrics="la la"))


def test_long_song_is_shrunk_under_the_limit():
    cue = dict(good_cue(), beats=[i * 0.41 for i in range(1500)], energy=[55] * 1200)
    assert len(cuelib.dumps(cuelib.fit_size(cue))) <= cuelib.MAX_BYTES


@pytest.fixture
def cue_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(song_cues, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(song_cues, "CUES_DIR", tmp_path / "_data" / "song-cues")
    monkeypatch.setattr(song_cues, "REQUESTS_DIR", tmp_path / "_data" / "song-cues" / "requests")
    return tmp_path / "_data" / "song-cues"


def test_request_record_holds_only_the_slug(cue_dirs):
    assert song_cues.request("My Client Song.mp3", cue_dirs / "absent.mp3") is True
    rec = json.loads((cue_dirs / "requests" / "My_Client_Song.json").read_text())
    assert set(rec) == {"v", "slug", "requested_at"}


def test_request_fails_quiet(cue_dirs):
    cue_dirs.parent.mkdir(parents=True)
    cue_dirs.write_text("a file where the folder should be")
    assert song_cues.request("x.mp3", cue_dirs / "absent.mp3") is False


def test_api_track_fields(cue_dirs, tmp_path, monkeypatch):
    from routes import music
    gen = tmp_path / "gen"
    gen.mkdir()
    for n in ("has one.mp3", "has none.mp3"):
        (gen / n).write_bytes(b"x")
    (gen / "generated_metadata.json").write_text(json.dumps(
        {"has one.mp3": {"title": "t", "kind": "song", "lyrics": "[Verse]\nprivate words"}}))
    cue_dirs.mkdir(parents=True)
    (cue_dirs / "cues-has_one.json").write_text(json.dumps({"src_bytes": 1}))
    monkeypatch.setattr(music, "GENERATED_MUSIC_DIR", gen)
    tracks = {t["filename"]: t for t in music.get_music_files("generated")}
    a, b = tracks["has one.mp3"], tracks["has none.mp3"]
    assert (a["kind"], a["has_cues"], a["cues_url"]) == ("song", True, "/api/canvas/data/song-cues/cues-has_one.json")
    assert (b["kind"], b["has_cues"], b["cues_url"]) == (None, False, None)
    assert "private words" not in json.dumps(tracks)  # the list is readable without login


# ── a sheet belongs to one exact audio file ──────────────────────────────────
def music_dir(tmp_path, monkeypatch, files):
    from routes import music
    gen = tmp_path / "gen"
    gen.mkdir(exist_ok=True)
    for name, data in files.items():
        (gen / name).write_bytes(data)
    monkeypatch.setattr(music, "GENERATED_MUSIC_DIR", gen)
    return music, gen


def put_sheet(cue_dirs, slug, **extra):
    cue_dirs.mkdir(parents=True, exist_ok=True)
    (cue_dirs / f"cues-{slug}.json").write_text(json.dumps(extra))


def tracks_of(music):
    return {t["filename"]: t for t in music.get_music_files("generated")}


def test_reused_name_does_not_get_the_old_sheet(cue_dirs, tmp_path, monkeypatch):
    music, gen = music_dir(tmp_path, monkeypatch, {"song.mp3": b"old take"})
    put_sheet(cue_dirs, "song", src_bytes=8)
    assert tracks_of(music)["song.mp3"]["has_cues"] is True
    assert song_cues.request("song.mp3", gen / "song.mp3") is False
    (gen / "song.mp3").rename(gen / "song.mp3.deleted")
    (gen / "song.mp3").write_bytes(b"a different new song")
    t = tracks_of(music)["song.mp3"]
    assert (t["has_cues"], t["cues_url"]) == (False, None)
    assert music.get_latest_generated_track()["has_cues"] is False
    assert song_cues.request("song.mp3", gen / "song.mp3") is True
    put_sheet(cue_dirs, "song", src_bytes=20, padding="rewritten")  # the new sheet is noticed
    assert tracks_of(music)["song.mp3"]["has_cues"] is True


def test_sheet_without_src_bytes_does_not_count(cue_dirs, tmp_path, monkeypatch):
    music, _ = music_dir(tmp_path, monkeypatch, {"song.mp3": b"x"})
    put_sheet(cue_dirs, "song")
    assert tracks_of(music)["song.mp3"]["has_cues"] is False


@pytest.mark.parametrize("names", [("song.mp3", "song.wav"), ("canci\u00f3n.mp3", "canci\u00e9n.mp3")])
def test_slug_collision_advertises_only_the_analysed_file(cue_dirs, tmp_path, monkeypatch, names):
    a, b = names
    assert cuelib.slugify(a) == cuelib.slugify(b)
    music, _ = music_dir(tmp_path, monkeypatch, {a: b"analysed", b: b"the other file"})
    put_sheet(cue_dirs, cuelib.slugify(a), src_bytes=8)
    got = tracks_of(music)
    assert got[a]["has_cues"] is True and got[b]["has_cues"] is False


def test_latest_track_carries_the_new_fields(cue_dirs, tmp_path, monkeypatch):
    music, gen = music_dir(tmp_path, monkeypatch, {"new.mp3": b"abc"})
    (gen / "generated_metadata.json").write_text(json.dumps({"new.mp3": {"kind": "jingle"}}))
    put_sheet(cue_dirs, "new", src_bytes=3)
    t = music.get_latest_generated_track()
    assert (t["kind"], t["has_cues"], t["cues_url"]) == ("jingle", True, "/api/canvas/data/song-cues/cues-new.json")


def test_a_fifo_or_link_in_the_sheet_folder_is_ignored(cue_dirs, tmp_path):
    cue_dirs.mkdir(parents=True)
    os.mkfifo(cue_dirs / "cues-pipe.json")
    (tmp_path / "outside.json").write_text('{"src_bytes": 5}')
    (cue_dirs / "cues-link.json").symlink_to(tmp_path / "outside.json")
    assert song_cues.existing() == {"cues-pipe.json": None, "cues-link.json": None}


def test_src_bytes_in_schema():
    assert cuelib.validate(dict(good_cue(), src_bytes=10)) == []
    assert cuelib.validate(dict(good_cue(), src_bytes="10")) == ["src_bytes"]


# ── analysis script ──────────────────────────────────────────────────────────
FEAT = {"duration": 10.0}


def run_main(tmp_path, monkeypatch, *extra, lyric=False):
    """main() build stage with the pure build_cue swapped for a stub (audio features not needed)."""
    def stub(slug, feat, meta, timing, style):
        sec = [{"t0": 0, "t1": 10, "kind": "verse" if lyric else None, "energy": 0.5,
                "src": "lyrics" if lyric else "audio"}]
        return dict(good_cue(), slug=slug, sections=sec)
    monkeypatch.setattr(make_cues, "build_cue", stub)
    monkeypatch.setattr(sys, "argv", ["make_cues", "--music", str(tmp_path / "audio"), "--work",
                                      str(tmp_path / "work"), "--stage", "build", *extra])
    make_cues.main()


def put_audio(tmp_path, data):
    (tmp_path / "audio").mkdir(exist_ok=True)
    (tmp_path / "audio" / "s.mp3").write_bytes(data)
    feats = tmp_path / "work" / "features"
    feats.mkdir(parents=True, exist_ok=True)
    (feats / f"s.{len(data)}.json").write_text(json.dumps(FEAT))


def test_audio_only_never_replaces_a_lyric_sheet_without_the_flag(tmp_path, monkeypatch):
    put_audio(tmp_path, b"abcd")
    sheet = tmp_path / "work" / "out" / "cues-s.json"
    run_main(tmp_path, monkeypatch, lyric=True)
    run_main(tmp_path, monkeypatch)
    assert cuelib.lyric_based(json.loads(sheet.read_text()))
    run_main(tmp_path, monkeypatch, "--allow-lyric-downgrade")
    assert not cuelib.lyric_based(json.loads(sheet.read_text()))


def test_missing_rebuilds_a_reused_name_and_keeps_the_old_sheet(tmp_path, monkeypatch):
    out = tmp_path / "work" / "out"
    put_audio(tmp_path, b"abcd")
    run_main(tmp_path, monkeypatch, lyric=True)
    put_audio(tmp_path, b"new song")
    run_main(tmp_path, monkeypatch, "--missing")
    assert json.loads((out / "cues-s.json").read_text())["src_bytes"] == 8
    old = list(out.glob("cues-s.json.stale-*.old"))
    assert len(old) == 1 and json.loads(old[0].read_text())["src_bytes"] == 4


def test_features_of_the_old_audio_are_not_reused(tmp_path, monkeypatch):
    put_audio(tmp_path, b"abcd")
    (tmp_path / "audio" / "s.mp3").write_bytes(b"new song")  # no features for this one
    (tmp_path / "work" / "features" / "s.json").write_text(json.dumps(FEAT))  # old slug-only cache
    run_main(tmp_path, monkeypatch)
    assert not (tmp_path / "work" / "out" / "cues-s.json").exists()


def broken_init(threads):
    raise ImportError("no torch here")


def test_worker_that_cannot_start_stops_the_run(tmp_path):
    with pytest.raises(SystemExit, match="could not start"):
        list(make_cues.run_pool([("a", "b")], 2, 1, init=broken_init, work=str))


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs ffmpeg")
def test_half_copied_mp3_is_refused(tmp_path):
    whole, half = tmp_path / "whole.mp3", tmp_path / "half.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=20", "-codec:a", "libmp3lame",
                    str(whole)], check=True, timeout=120)
    half.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])

    def decoded(p):
        raw = subprocess.run(["ffmpeg", "-v", "quiet", "-i", str(p), "-f", "s16le", "-ac", "1", "-ar", "8000", "-"],
                             capture_output=True, timeout=120).stdout
        return len(raw) / 16000
    make_cues.check_length(whole, decoded(whole))
    with pytest.raises(ValueError, match="truncated"):
        make_cues.check_length(half, decoded(half))

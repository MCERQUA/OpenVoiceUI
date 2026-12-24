"""A song asked for by name: found in whichever list holds it, and the newest of a shared title.

The player's "Playlist 1" sends playlist=music, a fresh song often has the title of an older
one, and a file name with '#' in it used to give an address that stopped at the '#'.
"""
import json
import os
from urllib.parse import quote

import pytest
from flask import Flask

import routes.music as music_mod


@pytest.fixture
def env(tmp_path, monkeypatch):
    library, generated, state = tmp_path / "music", tmp_path / "generated_music", tmp_path / "state"
    for folder in (library, generated, state):
        folder.mkdir()
    monkeypatch.setattr(music_mod, "SONG_STATE_DIR", state)
    monkeypatch.setattr(music_mod, "MUSIC_DIR", library)
    monkeypatch.setattr(music_mod, "GENERATED_MUSIC_DIR", generated)
    monkeypatch.setattr(music_mod, "SHUFFLE_BAG_PATH", tmp_path / "bags.json")
    monkeypatch.setitem(music_mod.current_music_state, "current_playlist", "generated")
    monkeypatch.setitem(music_mod.current_music_state, "current_track", None)
    app = Flask(__name__)
    app.register_blueprint(music_mod.music_bp)
    client = app.test_client()

    def add(folder, filename, title, age):
        """A song with a title, made `age` seconds after the start of the story."""
        where = library if folder == "library" else generated
        meta_file = where / ("music_metadata.json" if folder == "library" else "generated_metadata.json")
        meta = json.loads(meta_file.read_text()) if meta_file.exists() else {}
        meta[filename] = {"title": title}
        meta_file.write_text(json.dumps(meta))
        (where / filename).write_bytes(filename.encode())
        os.utime(where / filename, (1_700_000_000 + age, 1_700_000_000 + age))

    def play(playlist, track):
        return client.get(f"/api/music?action=play&playlist={playlist}&track={quote(track)}").get_json()

    add.play, add.client = play, client
    return add


def test_a_generated_song_is_found_with_the_music_list_open(env):
    env("library", "old.mp3", "Old Tune", 0)
    env("generated", "made.mp3", "Made Tune", 1)
    data = env.play("music", "made.mp3")
    assert data["url"] == "/generated_music/made.mp3"
    assert data["playlist"] == "library"                      # "music" is the library under another name
    assert music_mod.current_music_state["current_playlist"] == "library"


@pytest.mark.parametrize("open_list", ["music", "library", "generated"])
def test_a_shared_title_means_the_newest_song_and_says_which(env, open_list):
    env("library", "theme.mp3", "Theme Song", 0)
    env("generated", "theme-song.mp3", "Theme Song", 10)
    env("generated", "theme-song-2.mp3", "Theme Song", 20)
    data = env.play(open_list, "theme song")
    assert data["track"]["filename"] == "theme-song-2.mp3"
    assert data["choices"] == 3 and "theme-song-2.mp3" in data["note"]


def test_a_file_name_still_means_that_file(env):
    env("generated", "theme-song.mp3", "Theme Song", 0)
    env("generated", "theme-song-2.mp3", "Theme Song", 10)
    data = env.play("generated", "theme-song.mp3")
    assert data["track"]["filename"] == "theme-song.mp3"
    assert "note" not in data and "choices" not in data
    env("library", "theme-song.mp3", "Theme Song", 0)          # the same file name in both folders:
    env("generated", "theme-song.mp3", "Theme Song", 30)       # the open list's, not the newer one
    assert env.play("library", "theme-song.mp3")["url"] == "/music/theme-song.mp3"


def test_the_address_of_a_file_with_a_hash_in_its_name_reaches_it(env):
    env("library", "take #2 100%.mp3", "Second Take", 0)
    url = env.play("library", "Second Take")["url"]
    assert url == "/music/take %232 100%25.mp3"
    got = env.client.get(url.replace(" ", "%20"))              # as a browser asks for it
    assert got.status_code == 200 and got.data == b"take #2 100%.mp3"


def test_a_server_fault_says_that_it_is_one(env, monkeypatch):
    def broken(playlist):
        raise OSError("disk")

    monkeypatch.setattr(music_mod, "get_music_files", broken)
    data = env.play("generated", "anything")
    assert data["action"] == "error" and data["error"] == "the music server had an error"

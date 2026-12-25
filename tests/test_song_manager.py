"""Song manager (services/song_manager.py and its routes in routes/music.py)."""

import json
import multiprocessing
import os
import threading

import pytest
from flask import Flask

from routes import music as music_mod
from routes import suno as suno_mod
from services.song_manager import SongManager


@pytest.fixture
def env(tmp_path, monkeypatch):
    library, generated = tmp_path / "music", tmp_path / "generated_music"
    library.mkdir()
    generated.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(music_mod, "SONG_STATE_DIR", state)
    monkeypatch.setattr(music_mod, "MUSIC_DIR", library)
    monkeypatch.setattr(music_mod, "GENERATED_MUSIC_DIR", generated)
    monkeypatch.setattr(suno_mod, "GENERATED_MUSIC_DIR", generated)
    monkeypatch.setattr(suno_mod, "GENERATED_METADATA_FILE", generated / "generated_metadata.json")
    # without a key /api/suno refuses every action and a "poll" never happens
    monkeypatch.setattr(suno_mod, "SUNO_API_KEY", "dummy")
    monkeypatch.setattr(suno_mod.song_cues, "request", lambda *a, **k: False)
    monkeypatch.setattr(music_mod, "SHUFFLE_BAG_PATH", tmp_path / "bags.json")
    for key, value in (("current_track", None), ("next_track", None), ("reserved_track", None),
                       ("current_playlist", "library"), ("playing", False),
                       ("dj_transition_pending", False)):
        monkeypatch.setitem(music_mod.current_music_state, key, value)
    app = Flask(__name__)
    app.register_blueprint(music_mod.music_bp)
    app.register_blueprint(suno_mod.suno_bp)
    return Env(app.test_client(), library, generated, state)


class Env:
    def __init__(self, client, library, generated, state):
        self.client, self.library, self.generated, self.state = client, library, generated, state

    def songs(self, count, folder=None, prefix="song"):
        """count generated songs with full details; returns their ids."""
        folder = folder or self.generated
        source = "generated" if folder == self.generated else "library"
        meta_file = folder / ("generated_metadata.json" if source == "generated" else "music_metadata.json")
        meta = json.loads(meta_file.read_text()) if meta_file.exists() else {}
        ids = []
        for i in range(count):
            name = f"{prefix}{i:03d}.mp3"
            (folder / name).write_bytes(f"{source}-{name}".encode())
            meta[name] = details(f"{prefix} {i}")
            ids.append(f"{source}/{name}")
        meta_file.write_text(json.dumps(meta))
        return ids

    def meta(self, folder=None):
        folder = folder or self.generated
        name = "generated_metadata.json" if folder == self.generated else "music_metadata.json"
        return json.loads((folder / name).read_text())

    def view(self):
        return self.client.get("/api/music/manage").get_json()

    def place(self, song_id):
        return next(s for s in self.view()["songs"] if s["id"] == song_id)["place"]

    def count(self, list_id):
        return next(p for p in self.view()["playlists"] if p["id"] == list_id)["count"]

    def do(self, action, songs, **extra):
        response = self.client.post("/api/music/manage", json={"action": action, "songs": songs, **extra})
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    def undo(self, result):
        response = self.client.post("/api/music/manage/undo", json={"undo": result["undo"]})
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    def playlist(self, name="Road trip"):
        return self.client.post("/api/music/playlists", json={"name": name}).get_json()["playlist"]["id"]

    def listed(self, list_id):
        data = self.client.get(f"/api/music?action=list&playlist={list_id}").get_json()
        return [t["filename"] for t in data["tracks"]]


def need_app_packages():
    """app.py needs these (all in requirements.txt). On CI a missing one FAILS: a login
    test must never be skipped there unnoticed."""
    for module in ("flask_cors", "flask_limiter", "flask_sock"):
        if os.environ.get("CI"):
            __import__(module)
        else:
            pytest.importorskip(module)


def details(title):
    return {"title": title, "lyrics": f"words of {title}", "suno_id": f"s-{title}",
            "task_id": f"t-{title}", "duration_seconds": 61}


@pytest.mark.parametrize("count", [1, 300])
class TestActions:
    def test_add_move_remove_and_undo(self, env, count):
        ids = env.songs(count)
        first, second = env.playlist("One"), env.playlist("Two")

        added = env.do("add", ids, to=first)
        assert added["changed"] == count and env.count(first) == count
        env.undo(added)
        assert env.count(first) == 0

        env.do("move", ids, **{"from": "all", "to": first})
        moved = env.do("move", ids, **{"from": first, "to": second})
        assert (env.count(first), env.count(second)) == (0, count)
        env.undo(moved)
        assert (env.count(first), env.count(second)) == (count, 0)

        removed = env.do("remove", ids, **{"from": first})
        assert env.count(first) == 0 and env.count("all") == count
        env.undo(removed)
        assert env.count(first) == count

    def test_other_and_back(self, env, count):
        ids = env.songs(count)
        mine = env.playlist()
        env.do("add", ids, to=mine)
        put = env.do("other", ids)
        assert put["changed"] == count
        assert (env.count("other"), env.count("all"), env.count(mine)) == (count, 0, 0)
        env.undo(put)
        assert (env.count("other"), env.count(mine)) == (0, count)
        env.do("other", ids)
        back = env.do("unother", ids)
        assert env.count("all") == count
        env.undo(back)
        assert env.count("other") == count

    def test_details_are_kept_through_delete_and_restore(self, env, count):
        ids = env.songs(count)
        mine = env.playlist()
        env.do("add", ids, to=mine)
        before = env.meta()

        deleted = env.do("delete", ids)
        assert deleted["changed"] == count
        assert env.meta() == {}
        assert len(list(env.generated.glob("*.deleted"))) == count
        gone = [s for s in env.view()["songs"] if s["place"] == "deleted"]
        assert sorted(s["title"] for s in gone) == sorted(m["title"] for m in before.values())

        restored = env.do("restore", [s["id"] for s in gone])
        assert restored["changed"] == count
        assert env.meta() == before
        assert env.count(mine) == count
        env.undo(restored)
        assert env.count("deleted") == count

    def test_undo_of_delete(self, env, count):
        ids = env.songs(count)
        before = env.meta()
        env.undo(env.do("delete", ids))
        assert env.meta() == before and env.count("all") == count

    def test_one_state_write_per_request(self, env, count, monkeypatch):
        ids = env.songs(count)
        writes = []
        real = SongManager._save_state
        monkeypatch.setattr(SongManager, "_save_state",
                            lambda self, state: (writes.append(1), real(self, state)))
        env.do("other", ids)
        assert len(writes) == 1
        env.do("delete", ids)
        assert len(writes) == 3  # delete: mark, then finish


class TestRestore:
    def test_name_taken_is_refused_and_nothing_is_overwritten(self, env):
        [song] = env.songs(1)
        deleted = env.do("delete", [song])
        (env.generated / "song000.mp3").write_bytes(b"a newer song")

        result = env.do("restore", deleted["undo"]["restore"])

        assert result["changed"] == 0 and "name" in result["skipped"][0]["reason"]
        assert (env.generated / "song000.mp3").read_bytes() == b"a newer song"
        assert next(env.generated.glob("song000.mp3.*.deleted")).read_bytes() == b"generated-song000.mp3"

    def test_deleting_the_same_name_twice_keeps_both(self, env):
        [song] = env.songs(1)
        env.do("delete", [song])
        (env.generated / "song000.mp3").write_bytes(b"second")
        env.do("delete", [song])
        assert len(list(env.generated.glob("*.deleted"))) == 2
        assert env.count("deleted") == 2

    def test_deleted_before_this_change(self, env):
        (env.generated / "old-summer_song.mp3.deleted").write_bytes(b"x")
        [gone] = env.view()["songs"]
        assert gone["place"] == "deleted" and gone["title"] == "old summer song"
        assert env.do("restore", [gone["id"]])["changed"] == 1
        assert (env.generated / "old-summer_song.mp3").read_bytes() == b"x"


class TestOldDeleteEndpoints:
    @pytest.mark.parametrize("url, answer", [
        ("/api/music/track/generated/song000.mp3",
         {"status": "deleted", "filename": "song000.mp3", "playlist": "generated"}),
        ("/api/suno/song/song000.mp3", {"ok": True}),
    ])
    def test_same_answer_and_details_kept(self, env, url, answer):
        env.songs(1)
        before = env.meta()
        got = env.client.delete(url).get_json()
        if "ok" in answer:
            assert got.pop("archived") == next(env.generated.glob("*.deleted")).name
        assert got == answer
        [gone] = env.view()["songs"]
        env.do("restore", [gone["id"]])
        assert env.meta() == before

    def test_missing_file(self, env):
        assert env.client.delete("/api/music/track/library/nope.mp3").status_code == 404
        assert env.client.delete("/api/suno/song/nope.mp3").status_code == 404


class TestSameSongInBothFolders:
    def twins(self, env):
        env.songs(1)
        env.songs(1, folder=env.library)
        (env.library / "song000.mp3").write_bytes((env.generated / "song000.mp3").read_bytes())
        return "generated/song000.mp3", "library/song000.mp3"

    def test_one_song_and_every_action_acts_on_both(self, env):
        main, copy = self.twins(env)
        assert [s["id"] for s in env.view()["songs"]] == [main]
        mine = env.playlist()
        env.do("add", [copy], to=mine)
        assert env.count(mine) == 1 and env.listed(mine) == ["song000.mp3"]

        put = env.do("other", [main])
        assert put["changed"] == 1
        assert env.listed("library") == [] and env.listed("generated") == []
        env.undo(put)
        assert env.listed("library") == ["song000.mp3"] and env.count(mine) == 1

        deleted = env.do("delete", [main])
        assert deleted["changed"] == 1
        assert not (env.library / "song000.mp3").exists()
        assert not (env.generated / "song000.mp3").exists()
        assert env.count("deleted") == 1 and env.count(mine) == 0

        env.undo(deleted)
        assert (env.library / "song000.mp3").exists() and (env.generated / "song000.mp3").exists()
        assert env.count("all") == 1 and env.count(mine) == 1

        env.do("delete", [main])
        [gone] = env.view()["songs"]
        env.do("restore", [gone["id"]])
        assert (env.library / "song000.mp3").exists() and (env.generated / "song000.mp3").exists()

    def test_old_delete_endpoint_takes_both(self, env):
        self.twins(env)
        assert env.client.delete("/api/music/track/library/song000.mp3").status_code == 200
        assert env.listed("generated") == [] and env.count("deleted") == 1

    def test_same_name_different_sound_stays_two_songs(self, env):
        env.songs(1)
        env.songs(1, folder=env.library)
        # same size, different content
        (env.library / "song000.mp3").write_bytes(b"x" * (env.generated / "song000.mp3").stat().st_size)
        assert len(env.view()["songs"]) == 2
        env.do("delete", ["generated/song000.mp3"])
        assert (env.library / "song000.mp3").exists()
        assert env.count("all") == 1

    def test_content_is_compared_once(self, env, monkeypatch):
        self.twins(env)
        env.view()

        def again(self, item):
            raise AssertionError("hashed twice")

        monkeypatch.setattr(SongManager, "_digest", again)
        assert len(env.view()["songs"]) == 1


class TestOtherNeverPlaysByItself:
    def test_lists_play_next_and_transition_leave_it_out(self, env):
        env.songs(4, folder=env.library)
        env.do("other", ["library/song000.mp3"])
        assert "song000.mp3" not in env.listed("library")
        for action in ["play", "next", "skip", "next_up"] * 8:
            data = env.client.get(f"/api/music?action={action}&playlist=library").get_json()
            assert data["track"]["filename"] != "song000.mp3"
        for _ in range(12):
            data = env.client.post("/api/music/transition", json={}).get_json()
            assert data["next_track"]["filename"] != "song000.mp3"

    def test_waiting_transition_is_dropped(self, env):
        env.songs(1, folder=env.library)
        env.client.post("/api/music/transition", json={})
        env.do("other", ["library/song000.mp3"])
        assert env.client.get("/api/music/transition").get_json()["transition_pending"] is False

    def test_exact_name_still_plays_it(self, env):
        env.songs(2)
        env.do("other", ["generated/song000.mp3"])
        data = env.client.get("/api/music?action=play&playlist=generated&track=song%200").get_json()
        assert data["track"]["filename"] == "song000.mp3"
        data = env.client.get("/api/music?action=play&playlist=generated&track=song").get_json()
        assert data["track"]["filename"] == "song001.mp3"

    @pytest.mark.parametrize("open_list", ["library", "generated", "all", "mine", "other"])
    @pytest.mark.parametrize("where", ["generated", "library"])
    def test_exact_name_plays_from_a_list_that_is_not_open(self, env, open_list, where):
        env.songs(2, prefix="made")
        env.songs(2, folder=env.library, prefix="lib")
        if open_list == "mine":
            open_list = env.playlist()
        name, prefix = ("made001", "/generated_music/") if where == "generated" else ("lib001", "/music/")
        for asked in (f"{name}.mp3", f"{name[:-3]}%201"):
            data = env.client.get(f"/api/music?action=play&playlist={open_list}&track={asked}").get_json()
            assert data.get("url") == f"{prefix}{name}.mp3", data
        # only an exact name reaches over: half a name stays in the open list
        if open_list == "library" and where == "generated":
            assert env.client.get("/api/music?action=play&playlist=library&track=made").get_json()["action"] == "error"

    def test_exact_name_prefers_the_open_list_and_leaves_other_for_last(self, env):
        env.songs(1, prefix="same")
        env.songs(1, folder=env.library, prefix="same")
        play = lambda which: env.client.get(f"/api/music?action=play&playlist={which}&track=same000.mp3").get_json()["url"]
        assert play("library") == "/music/same000.mp3"
        assert play("generated") == "/generated_music/same000.mp3"
        env.do("other", ["library/same000.mp3"])
        assert play("library") == "/generated_music/same000.mp3"

    def test_asking_for_the_other_pile_plays_it(self, env):
        env.songs(2)
        env.do("other", ["generated/song000.mp3"])
        data = env.client.get("/api/music?action=play&playlist=other").get_json()
        assert data["track"]["filename"] == "song000.mp3"


class TestDeletedStaysDeleted:
    """A replayed Suno callback or a late status poll after the person deleted the song."""

    def arrange(self, env, monkeypatch, clip_id):
        clip = {"id": clip_id, "title": "song000", "audioUrl": "https://tempfile.aiquickdraw.com/a.mp3",
                "audio_url": "https://tempfile.aiquickdraw.com/a.mp3", "duration": 3}

        class Audio:
            status_code = 200
            headers = {}
            text = ""

            def iter_content(self, chunk_size=1):
                return [b"downloaded"]

            def json(self):
                return {"code": 200, "data": {"status": "SUCCESS", "response": {"sunoData": [clip]}}}

        monkeypatch.setattr(suno_mod, "SUNO_WEBHOOK_SECRET", "")
        monkeypatch.setattr(suno_mod, "_task_was_submitted", lambda task_id: True)
        monkeypatch.setattr(suno_mod, "_is_safe_download_url", lambda url: True)
        monkeypatch.setattr(suno_mod, "_safe_get", lambda *a, **k: Audio())
        self.polls = []
        monkeypatch.setattr(suno_mod.http_requests, "get",
                            lambda url, **k: (self.polls.append(url), Audio())[1])
        monkeypatch.setattr(suno_mod, "_schedule_lyrics_fetch", lambda *a, **k: None)
        monkeypatch.setattr(suno_mod, "_task_log", lambda *a, **k: None)
        monkeypatch.setattr(suno_mod, "GENERATED_METADATA_FILE",
                            env.generated / "generated_metadata.json")
        monkeypatch.setattr(suno_mod, "completed_songs_queue", [])
        monkeypatch.setitem(suno_mod.suno_jobs, "job1",
                            {"task_id": "task1", "created_at": 0, "status": "pending", "title": "song000"})
        return {"code": 200, "data": {"callbackType": "complete", "task_id": "task1", "data": [clip]}}

    def deliver(self, env, how, body):
        if how == "callback":
            assert env.client.post("/api/suno/callback", json=body).status_code == 200
        else:
            answer = env.client.get("/api/suno?action=status&job_id=job1")
            assert answer.status_code == 200
            assert len(self.polls) == 1 and "record-info" in self.polls[0]

    def audio(self, env):
        return sorted(p.name for p in env.generated.glob("*.mp3"))

    @pytest.mark.parametrize("how", ["callback", "poll"])
    def test_deleted_song_is_not_downloaded_again(self, env, monkeypatch, how):
        env.songs(1)  # its suno_id is "s-song 0"
        env.do("delete", ["generated/song000.mp3"])
        self.deliver(env, how, self.arrange(env, monkeypatch, "s-song 0"))
        assert self.audio(env) == []

    @pytest.mark.parametrize("how", ["callback", "poll"])
    def test_new_song_is_still_saved(self, env, monkeypatch, how):
        env.songs(1)
        env.do("delete", ["generated/song000.mp3"])
        self.deliver(env, how, self.arrange(env, monkeypatch, "a-new-id"))
        # saved, but not under the deleted song's name
        assert self.audio(env) == ["song000-2.mp3"]
        assert env.meta()["song000-2.mp3"]["suno_id"] == "a-new-id"

    @pytest.mark.parametrize("how", ["callback", "poll"])
    def test_download_never_overwrites_a_song_restored_meanwhile(self, env, monkeypatch, how):
        env.songs(1)
        deleted = env.do("delete", ["generated/song000.mp3"])
        body = self.arrange(env, monkeypatch, "a-new-id")
        download = suno_mod._safe_get

        def restore_while_downloading(*a, **k):
            env.undo(deleted)
            return download(*a, **k)

        monkeypatch.setattr(suno_mod, "_safe_get", restore_while_downloading)
        self.deliver(env, how, body)
        assert (env.generated / "song000.mp3").read_bytes() == b"generated-song000.mp3"
        assert env.meta()["song000.mp3"] == details("song 0")
        assert (env.generated / "song000-2.mp3").read_bytes() == b"downloaded"
        assert env.meta()["song000-2.mp3"]["suno_id"] == "a-new-id"

    @pytest.mark.parametrize("how", ["callback", "poll"])
    def test_late_delivery_keeps_the_owners_title(self, env, monkeypatch, how):
        env.songs(1)
        env.do("rename", ["generated/song000.mp3"], title="My own name")
        self.deliver(env, how, self.arrange(env, monkeypatch, "s-song 0"))
        assert env.meta()["song000.mp3"]["title"] == "My own name"


class TestAssistantLists:
    def test_suno_list_and_latest_leave_out_other_and_deleted(self, env):
        env.songs(3)
        env.do("delete", ["generated/song002.mp3"])
        env.do("other", ["generated/song001.mp3"])
        listed = env.client.get("/api/suno?action=list").get_json()
        assert [s["filename"] for s in listed["songs"]] == ["song000.mp3"]
        latest = env.client.get("/api/music?action=latest").get_json()
        assert latest["track"]["filename"] == "song000.mp3"


class TestAllSongs:
    def test_both_folders_pairs_once_without_other_or_deleted(self, env):
        env.songs(3)
        env.songs(2, folder=env.library, prefix="lib")
        (env.library / "song000.mp3").write_bytes((env.generated / "song000.mp3").read_bytes())
        env.do("other", ["generated/song001.mp3"])
        env.do("delete", ["generated/song002.mp3"])
        expected = ["lib000.mp3", "lib001.mp3", "song000.mp3"]
        assert env.listed("all") == expected

        heard = {}
        for action in ["play", "next", "skip"]:
            data = env.client.get(f"/api/music?action={action}&playlist=all").get_json()
            heard[data["track"]["filename"]] = data
            synced = env.client.get("/api/music?action=sync").get_json()
            assert synced["url"] == data["url"]
        assert sorted(heard) == expected
        for name, data in heard.items():
            folder = "generated" if name.startswith("song") else "library"
            assert data["track"]["playlist"] == folder
            assert data["url"] == ("/generated_music/" if folder == "generated" else "/music/") + name
            assert data["playlist"] == "all"

        # no playlist parameter: it carries on with All songs, and so does the transition
        assert env.client.get("/api/music?action=next").get_json()["playlist"] == "all"
        for _ in range(8):
            data = env.client.post("/api/music/transition", json={}).get_json()
            assert data["next_track"]["filename"] in expected

    def test_exact_name_finds_an_other_song(self, env):
        env.songs(2)
        env.do("other", ["generated/song001.mp3"])
        data = env.client.get("/api/music?action=play&playlist=all&track=song%201").get_json()
        assert data["url"] == "/generated_music/song001.mp3"


class TestOwnPlaylists:
    def test_play_shuffle_and_order(self, env):
        a = env.songs(3)
        b = env.songs(1, folder=env.library, prefix="lib")
        mine = env.playlist()
        env.do("add", [a[0], a[1], b[0]], to=mine)
        response = env.client.post(f"/api/music/playlists/{mine}/order", json={"songs": [b[0], a[1], a[0]]})
        assert response.get_json()["ok"]
        assert env.listed(mine) == ["lib000.mp3", "song001.mp3", "song000.mp3"]

        heard = [env.client.get(f"/api/music?action=next&playlist={mine}").get_json() for _ in range(3)]
        assert sorted(d["track"]["filename"] for d in heard) == ["lib000.mp3", "song000.mp3", "song001.mp3"]
        assert all(d["url"].endswith(d["track"]["filename"]) for d in heard)
        env.undo(response.get_json())
        assert env.listed(mine) == ["song000.mp3", "song001.mp3", "lib000.mp3"]

        entry = next(p for p in env.client.get("/api/music/playlists").get_json()["playlists"]
                     if p["name"] == mine)
        assert entry["title"] == "Road trip" and entry["track_count"] == 3

    @pytest.mark.parametrize("together", [True, False])
    def test_deleted_songs_return_to_their_places(self, env, together):
        ids = env.songs(6)
        mine = env.playlist()
        env.do("add", ids, to=mine)
        before = env.listed(mine)
        picked = [ids[4], ids[2], ids[1], ids[3]]  # ticked in another order than the list has
        if together:
            env.undo(env.do("delete", picked))
        else:
            for song in picked:
                env.do("delete", [song])
            gone = [s["id"] for s in env.view()["songs"] if s["place"] == "deleted"]
            env.do("restore", gone)
        assert env.listed(mine) == before

    def test_delete_playlist_undo_and_names(self, env):
        ids = env.songs(2)
        mine = env.playlist()
        env.do("add", ids, to=mine)
        assert env.client.post("/api/music/playlists", json={"name": "road TRIP"}).status_code == 409
        assert env.client.post("/api/music/playlists", json={"name": "Other"}).status_code == 409
        assert env.client.post("/api/music/playlists", json={"name": "  "}).status_code == 400
        assert env.client.patch(f"/api/music/playlists/{mine}", json={"name": "Drive"}).status_code == 200
        dropped = env.client.delete(f"/api/music/playlists/{mine}").get_json()
        assert env.count("all") == 2
        assert env.client.get(f"/api/music?action=play&playlist={mine}").status_code == 404
        env.undo(dropped)
        assert env.count(mine) == 2

    def test_rename_song_and_undo(self, env):
        [song] = env.songs(1)
        result = env.do("rename", [song], title="New name")
        assert env.meta()["song000.mp3"]["title"] == "New name"
        assert env.meta()["song000.mp3"]["lyrics"] == "words of song 0"
        env.undo(result)
        assert env.meta()["song000.mp3"]["title"] == "song 0"


class TestBadInput:
    @pytest.mark.parametrize("bad", ["generated/../secret.mp3", "../secret.mp3", "/etc/passwd",
                                     "library/../../x.mp3", "spotify/x.mp3", "generated/link.mp3"])
    def test_path_tricks_and_links_are_skipped(self, env, tmp_path, bad):
        (tmp_path / "secret.mp3").write_bytes(b"s")
        (env.generated / "link.mp3").symlink_to(tmp_path / "secret.mp3")
        result = env.do("delete", [bad])
        assert result["changed"] == 0 and [s["id"] for s in result["skipped"]] == [bad]
        assert (tmp_path / "secret.mp3").read_bytes() == b"s"
        assert (env.generated / "link.mp3").is_symlink()

    def test_odd_names(self, env):
        name = "  Caf\u00e9 night. v2..final #1?.mp3"
        (env.generated / name).write_bytes(b"x")
        song = f"generated/{name}"
        env.undo(env.do("delete", [song]))
        assert (env.generated / name).read_bytes() == b"x"
        assert "%23" in env.view()["songs"][0]["url"]

    def test_vanished_song_does_not_break_lists(self, env):
        ids = env.songs(2)
        mine = env.playlist()
        env.do("add", ids, to=mine)
        (env.generated / "song000.mp3").rename(env.generated / "elsewhere.bin")
        assert env.count(mine) == 1 and env.listed(mine) == ["song001.mp3"]
        assert env.do("other", [ids[0]])["skipped"][0]["id"] == ids[0]

    def test_unreadable_state_is_not_overwritten(self, env):
        [song] = env.songs(1)
        (env.state / "song_manager.json").write_text("{broken")
        response = env.client.post("/api/music/manage", json={"action": "delete", "songs": [song]})
        assert response.status_code == 409
        assert (env.state / "song_manager.json").read_text() == "{broken"
        assert (env.generated / "song000.mp3").exists()

    def test_state_files_are_outside_every_served_folder(self, env):
        [song] = env.songs(1)
        env.do("delete", [song])
        for folder in (env.library, env.generated):
            assert list(folder.glob("song_manager*")) == []
        assert (env.state / "song_manager.json").exists() and (env.state / "song_manager.bak.json").exists()
        for url in ("/music/", "/generated_music/"):
            for name in ("song_manager.json", "song_manager.bak.json"):
                assert env.client.get(url + name).status_code == 404

    def test_real_state_folder_is_not_served(self):
        import importlib
        source = importlib.util.find_spec("routes.music").origin
        text = open(source, encoding="utf-8").read()
        assert "SONG_STATE_DIR = DB_PATH.parent\n" in text


def _other_one_by_one(library, generated, state, ids):
    manager = SongManager(library, generated, state)
    for song_id in ids:
        manager.change("other", [song_id])


class TestStaleSaves:
    """Another writer acting in the middle of a save must lose nothing."""

    def test_new_song_saved_while_a_restore_happens(self, env, monkeypatch):
        env.songs(1)
        deleted = env.do("delete", ["generated/song000.mp3"])
        guess = suno_mod._guess_genre

        def restore_first(text):
            env.undo(deleted)
            return guess(text)

        monkeypatch.setattr(suno_mod, "_guess_genre", restore_first)
        suno_mod._add_song_to_metadata("fresh.mp3", "Fresh", "p", "s", song_id="f1", task_id="t1")
        assert env.meta()["song000.mp3"] == details("song 0")
        assert env.meta()["fresh.mp3"]["title"] == "Fresh"

    @pytest.mark.parametrize("action", ["delete", "restore"])
    def test_delete_and_restore_keep_a_song_added_meanwhile(self, env, monkeypatch, action):
        env.songs(2)
        ids = ["generated/song000.mp3"]
        deleted = env.do("delete", ids) if action == "restore" else None
        rename, added = SongManager._rename, []

        def add_then_rename(self, *a):
            if not added:
                added.append(1)
                suno_mod._add_song_to_metadata("fresh.mp3", "Fresh", "p", "s", song_id="f1", task_id="t1")
            return rename(self, *a)

        monkeypatch.setattr(SongManager, "_rename", add_then_rename)
        if action == "delete":
            env.do("delete", ids)
        else:
            env.undo(deleted)
        assert env.meta()["fresh.mp3"]["title"] == "Fresh"


class Crash(BaseException):
    """The process stopping: nothing in the code may catch it."""


def crash_points():
    names = [n for n in ("_save_state", "_rename", "update_metadata", "_save_meta") if hasattr(SongManager, n)]
    return [(name, nth, after) for name in names for nth in (1, 2, 3, 4) for after in (False, True)] \
        + [("unlink", nth, False) for nth in (1, 2)]


class TestCrashAtEveryStep:
    def arrange(self, env):
        env.songs(3)
        env.songs(1, folder=env.library)  # a pair of song000 in both folders
        (env.library / "song000.mp3").write_bytes((env.generated / "song000.mp3").read_bytes())
        mine = env.playlist()
        env.do("add", ["generated/song001.mp3", "generated/song000.mp3", "generated/song002.mp3"], to=mine)
        env.do("other", ["generated/song002.mp3"])
        return self.snapshot(env)

    def snapshot(self, env):
        return (env.meta(), env.meta(env.library), env.view()["playlists"],
                sorted((s["id"], s["title"], s["place"], tuple(s["playlists"])) for s in env.view()["songs"]),
                sorted(p.name for d in (env.library, env.generated) for p in d.glob("*.mp3*")))

    def crash(self, monkeypatch, point, work):
        name, nth, after = point
        calls = []
        with monkeypatch.context() as patch:
            owner = os if name == "unlink" else SongManager
            real = getattr(owner, name)

            def fail(*a, **k):
                if name == "unlink" and "dir_fd" not in k:
                    return real(*a, **k)
                calls.append(1)
                if len(calls) != nth:
                    return real(*a, **k)
                if after:
                    real(*a, **k)
                raise Crash()

            patch.setattr(owner, name, fail)
            try:
                work()
            except Crash:
                return True
        return False

    def everything_comes_back(self, env, before):
        gone = [s["id"] for s in env.view()["songs"] if s["place"] == "deleted"]
        if gone:
            env.do("restore", gone)
        assert self.snapshot(env) == before

    ALL = ["generated/song000.mp3", "generated/song001.mp3", "generated/song002.mp3"]

    @pytest.mark.parametrize("point", crash_points())
    def test_crash_during_delete(self, env, monkeypatch, point):
        before = self.arrange(env)
        manager = music_mod.song_manager()
        if not self.crash(monkeypatch, point, lambda: manager.change("delete", self.ALL)):
            pytest.skip("delete has no such step")
        self.everything_comes_back(env, before)

    @pytest.mark.parametrize("point", crash_points())
    def test_crash_during_restore(self, env, monkeypatch, point):
        before = self.arrange(env)
        manager = music_mod.song_manager()
        ids = manager.change("delete", self.ALL)["undo"]["restore"]
        if not self.crash(monkeypatch, point, lambda: manager.change("restore", ids)):
            pytest.skip("restore has no such step")
        self.everything_comes_back(env, before)


class TestCurrentList:
    @pytest.mark.parametrize("query", ["playlist=other&track=song000.mp3",
                                       "playlist=generated&track=song001.mp3&preview=1"])
    def test_listening_to_one_song_does_not_switch_lists(self, env, query):
        env.songs(3)
        env.do("other", ["generated/song000.mp3"])
        env.client.get("/api/music?action=list&playlist=all")
        assert env.client.get(f"/api/music?action=play&{query}").get_json()["action"] == "play"
        for _ in range(6):
            data = env.client.get("/api/music?action=next").get_json()
            assert data["playlist"] == "all" and data["track"]["filename"] != "song000.mp3"
        data = env.client.post("/api/music/transition", json={}).get_json()
        assert data["next_track"]["filename"] != "song000.mp3"

    @pytest.mark.parametrize("selected", ["own", "other"])
    def test_exact_name_finds_an_other_song_from_any_list(self, env, selected):
        ids = env.songs(3)
        env.do("other", [ids[0], ids[1]])
        list_id = "other"
        if selected == "own":
            list_id = env.playlist()
            env.do("add", [ids[2]], to=list_id)
        data = env.client.get(f"/api/music?action=play&playlist={list_id}&track=song%201").get_json()
        assert data["track"]["filename"] == "song001.mp3"


class TestDamagedState:
    def test_last_good_copy_is_used(self, env):
        env.songs(2)
        env.do("other", ["generated/song000.mp3"])
        (env.state / "song_manager.json").write_text("{broken")
        assert env.listed("generated") == ["song001.mp3"]
        env.do("delete", ["generated/song001.mp3"])
        assert env.count("other") == 1
        [aside] = env.state.glob("song_manager.json.damaged-*")
        assert aside.read_text() == "{broken"

    def test_both_damaged_refuses_and_keeps_them(self, env):
        [song] = env.songs(1)
        env.do("other", [song])
        for name in ("song_manager.json", "song_manager.bak.json"):
            (env.state / name).write_text("{broken")
        response = env.client.post("/api/music/manage", json={"action": "delete", "songs": [song]})
        assert response.status_code == 409 and response.get_json()["error"]
        assert (env.state / "song_manager.json").read_text() == "{broken"
        assert env.client.get("/music/song_manager.bak.json").status_code == 404


class TestLogin:
    def test_the_manage_view_needs_login(self, env, monkeypatch):
        need_app_packages()
        monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_ZHVtbXkuY2xlcmsuYWNjb3VudHMuZGV2JA")
        from app import create_app
        app, _ = create_app(config_override={"TESTING": True})
        app.register_blueprint(music_mod.music_bp)
        client = app.test_client()
        assert client.get("/api/music?action=list").status_code == 200    # the shared songs stay open
        assert client.get("/api/music?action=status").status_code == 401
        assert client.get("/api/music/manage").status_code == 401
        assert client.get("/api/music/manage/").status_code in (401, 404)


def _churn(library, generated, state, ids):
    manager = SongManager(library, generated, state)
    for _ in range(3):
        undo = manager.change("delete", ids)["undo"]
        manager.undo(undo)


def _arrivals():
    for i in range(30):
        suno_mod._add_song_to_metadata(f"new{i}.mp3", f"New {i}", "p", "s", song_id=f"n{i}", task_id="t")


class TestHammering:
    @pytest.mark.parametrize("worker", [threading.Thread, multiprocessing.get_context("fork").Process])
    def test_delete_restore_and_add_lose_nothing(self, env, worker):
        ids = env.songs(12)
        mine = env.playlist()
        env.do("add", ids, to=mine)
        before = env.meta()
        workers = [worker(target=_churn, args=(env.library, env.generated, env.state, ids[n::2])) for n in range(2)]
        workers.append(worker(target=_arrivals))
        for w in workers:
            w.start()
        for w in workers:
            w.join(120)
        after = env.meta()
        assert {k: after.get(k) for k in before} == before
        assert [k for k in (f"new{i}.mp3" for i in range(30)) if k not in after] == []
        assert env.count(mine) == 12


class TestTwoWritersAtOnce:
    @pytest.mark.parametrize("worker", [threading.Thread, multiprocessing.get_context("fork").Process])
    def test_nothing_is_lost(self, env, worker):
        ids = env.songs(40)
        workers = [worker(target=_other_one_by_one, args=(env.library, env.generated, env.state, ids[n::2]))
                   for n in range(2)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(60)
        assert env.count("other") == 40


# ---------------------------------------------------------------------------
# No song is ever written over
# ---------------------------------------------------------------------------

import errno  # noqa: E402
import io  # noqa: E402

from routes import workspace as workspace_mod  # noqa: E402
from services import song_manager as manager_mod  # noqa: E402


@pytest.fixture
def explorer(env, monkeypatch):
    monkeypatch.setitem(workspace_mod._WRITABLE_MAP, "Music", env.library)
    monkeypatch.setitem(workspace_mod._WRITABLE_MAP, "AI-Music", env.generated)
    app = Flask(__name__)
    app.register_blueprint(workspace_mod.workspace_bp)
    return app.test_client()


def every_content(folder):
    return sorted(p.read_bytes() for p in folder.rglob("*") if p.is_file() and not p.name.endswith(".json"))


def upload(env, name, content):
    response = env.client.post("/api/music/upload", data={"file": (io.BytesIO(content), name)},
                               content_type="multipart/form-data")
    assert response.status_code == 200, response.get_json()
    return response.get_json()["filename"]


class TestNoSongIsOverwritten:
    def test_popup_delete_upload_then_explorer_delete(self, env, explorer):
        (env.library / "theme.mp3").write_bytes(b"ORIGINAL")
        env.do("delete", ["library/theme.mp3"])
        (env.library / "theme.mp3").write_bytes(b"newer")
        assert explorer.delete("/api/workspace/file?path=Music/theme.mp3").status_code == 200
        assert every_content(env.library) == [b"ORIGINAL", b"newer"]

    def test_explorer_delete_twice_and_over_an_old_style_name(self, env, explorer):
        (env.library / "theme.mp3.deleted").write_bytes(b"old image")
        for content in (b"one", b"two"):
            (env.library / "theme.mp3").write_bytes(content)
            assert explorer.delete("/api/workspace/file?path=Music/theme.mp3").status_code == 200
        assert every_content(env.library) == [b"old image", b"one", b"two"]

    def test_deleted_name_is_its_own(self, env):
        [song] = env.songs(1)
        deleted = env.do("delete", [song])["undo"]["restore"][0]
        assert deleted != song + ".deleted" and deleted.endswith("-1.deleted")

    def test_upload_over_an_existing_name(self, env):
        assert upload(env, "theme.mp3", b"first") == "theme.mp3"
        assert upload(env, "theme.mp3", b"second") == "theme-2.mp3"
        assert upload(env, "the!me.mp3", b"third") == "theme-3.mp3"
        assert every_content(env.library) == [b"first", b"second", b"third"]

    def test_long_names_equal_after_the_cut(self, env):
        a, b = upload(env, "x" * 50 + "one.mp3", b"first"), upload(env, "x" * 50 + "two.mp3", b"second")
        assert a != b and every_content(env.library) == [b"first", b"second"]

    def test_upload_does_not_take_a_deleted_name(self, env):
        upload(env, "theme.mp3", b"first")
        env.do("delete", ["library/theme.mp3"])
        assert upload(env, "theme.mp3", b"second") == "theme-2.mp3"

    def test_upload_over_a_planted_link(self, env, tmp_path):
        (tmp_path / "secret").write_bytes(b"s")
        (env.library / "theme.mp3").symlink_to(tmp_path / "secret")
        assert upload(env, "theme.mp3", b"new") == "theme-2.mp3"
        assert (tmp_path / "secret").read_bytes() == b"s"

    @pytest.mark.parametrize("path, folder", [("Music/theme.mp3", "library"),
                                              ("AI-Music/theme.mp3", "generated"),
                                              ("AI-Music/sfx/theme.mp3", "generated")])
    def test_explorer_save_over_a_song(self, env, explorer, path, folder):
        target = getattr(env, folder) / path.split("/", 1)[1]
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"ORIGINAL")
        answer = explorer.put(f"/api/workspace/file?path={path}", json={"content": "text"}).get_json()
        assert answer["path"] == path.replace("theme.mp3", "theme-2.mp3")
        assert target.read_bytes() == b"ORIGINAL"
        assert (target.parent / "theme-2.mp3").read_bytes() == b"text"

    def test_explorer_save_over_a_deleted_song_file(self, env, explorer):
        (env.library / "a.mp3.deleted").write_bytes(b"ORIGINAL")
        explorer.put("/api/workspace/file?path=Music/a.mp3.deleted", json={"content": "text"})
        assert (env.library / "a.mp3.deleted").read_bytes() == b"ORIGINAL"

    def test_generated_sound_and_conversion_downloads(self, env, monkeypatch):
        (env.generated / "wav").mkdir()
        (env.generated / "wav" / "a.wav").write_bytes(b"ORIGINAL")

        class Answer:
            status_code, headers = 200, {}

            def iter_content(self, chunk_size=1):
                return [b"new"]

        monkeypatch.setattr(suno_mod, "_is_safe_download_url", lambda url: True)
        monkeypatch.setattr(suno_mod, "_safe_get", lambda *a, **k: Answer())
        assert suno_mod._download_capped("https://x/a", env.generated / "wav" / "a.wav")
        assert (env.generated / "wav" / "a.wav").read_bytes() == b"ORIGINAL"

    @pytest.mark.parametrize("kernel", [True, False])
    def test_volume_without_hard_links(self, env, monkeypatch, kernel):
        def refused(*a, **k):
            raise PermissionError(errno.EPERM, "no links")

        monkeypatch.setattr(os, "link", refused)
        if not kernel:
            return self.refuses_without_a_safe_rename(env, monkeypatch)
        [song] = env.songs(1)
        env.undo(env.do("delete", [song]))
        assert (env.generated / "song000.mp3").read_bytes() == b"generated-song000.mp3"
        assert upload(env, "theme.mp3", b"first") == "theme.mp3"
        assert upload(env, "theme.mp3", b"second") == "theme-2.mp3"
        dfd = os.open(env.library, os.O_RDONLY)
        try:
            with pytest.raises(FileExistsError):
                manager_mod.rename_no_replace(dfd, "theme.mp3", "theme-2.mp3")
        finally:
            os.close(dfd)
        assert every_content(env.library) == [b"first", b"second"]

    def refuses_without_a_safe_rename(self, env, monkeypatch):
        [song] = env.songs(1)
        real = manager_mod.ctypes.CDLL
        deleted = env.do("delete", [song])
        monkeypatch.setattr(manager_mod.ctypes, "CDLL", lambda *a, **k: object())
        said = manager_mod.NO_SAFE_RENAME
        result = env.client.post("/api/music/manage", json={
            "action": "restore", "songs": deleted["undo"]["restore"]}).get_json()
        assert result["changed"] == 0 and result["skipped"][0]["reason"] == said
        assert env.count("deleted") == 1
        monkeypatch.setattr(manager_mod.ctypes, "CDLL", real)
        env.undo(deleted)
        monkeypatch.setattr(manager_mod.ctypes, "CDLL", lambda *a, **k: object())

        result = env.do("delete", [song])
        assert result["changed"] == 0 and result["skipped"][0]["reason"] == said
        for url in ("/api/music/track/generated/song000.mp3", "/api/suno/song/song000.mp3"):
            response = env.client.delete(url)
            assert response.status_code == 409 and response.get_json()["error"] == said
        assert (env.generated / "song000.mp3").read_bytes() == b"generated-song000.mp3"
        assert every_content(env.library) == [] and env.meta()["song000.mp3"] == details("song 0")

    def test_restore_checks_every_name_before_touching_anything(self, env):
        env.songs(1)
        env.songs(1, folder=env.library)
        (env.library / "song000.mp3").write_bytes((env.generated / "song000.mp3").read_bytes())
        deleted = env.do("delete", ["generated/song000.mp3"])
        (env.library / "song000.mp3").write_bytes(b"newer")  # only one of the pair is taken
        newer = {"song000.mp3": {"title": "Newer song", "lyrics": "newer words"}}
        (env.library / "music_metadata.json").write_text(json.dumps(newer))
        result = env.client.post("/api/music/manage", json={
            "action": "restore", "songs": deleted["undo"]["restore"]}).get_json()
        assert result["changed"] == 0 and result["skipped"]
        assert env.meta(env.library) == newer
        assert not (env.generated / "song000.mp3").exists()


class TestDamagedMetadata:
    BROKEN = '{"song000.mp3": {"title": "T", "lyrics": "L"}  CUT'

    def test_changes_are_refused_and_the_file_kept(self, env):
        [song] = env.songs(1)
        file = env.generated / "generated_metadata.json"
        file.write_text(self.BROKEN)
        for body in ({"action": "delete"}, {"action": "rename", "title": "x"}):
            response = env.client.post("/api/music/manage", json={**body, "songs": [song]})
            assert response.status_code == 409
        response = env.client.put("/api/music/track/generated/song000.mp3/metadata", json={"title": "x"})
        assert response.status_code == 409
        assert file.read_text() == self.BROKEN and (env.generated / "song000.mp3").exists()

    def test_a_new_song_keeps_a_copy_and_the_owner_is_told(self, env):
        env.songs(1)
        assert "notice" not in env.view()
        (env.generated / "generated_metadata.json").write_text(self.BROKEN)
        suno_mod._add_song_to_metadata("new.mp3", "New", "p", "s", song_id="n", task_id="t")
        [kept] = env.generated.glob("generated_metadata.json.damaged-*")
        assert kept.read_text() == self.BROKEN
        assert "damaged" in env.view()["notice"]


class TestSmallThings:
    @pytest.mark.parametrize("bad", [[], {}, 5])
    def test_add_with_an_odd_from(self, env, bad):
        [song] = env.songs(1)
        assert env.do("add", [song], to="all", **{"from": bad})["ok"]

    def pairs(self, env, count=3):
        env.songs(count)
        env.songs(count, folder=env.library)
        for i in range(count):
            name = f"song{i:03d}.mp3"
            (env.library / name).write_bytes((env.generated / name).read_bytes())

    def cached(self, env):
        file = env.state / "song_manager_hashes.json"
        return len(json.loads(file.read_text())) if file.exists() else 0

    def test_hash_cache_is_written_once_when_quick(self, env, monkeypatch):
        self.pairs(env)
        real, writes = SongManager._save_hashes, []
        monkeypatch.setattr(SongManager, "_save_hashes",
                            lambda self, cache: (writes.append(len(cache)), real(self, cache)))
        music_mod.song_manager().view()
        assert writes == [3] and self.cached(env) == 3

    def test_hash_cache_is_written_along_the_way_when_slow(self, env, monkeypatch):
        self.pairs(env)
        clock, on_disk = [0], []
        monkeypatch.setattr(manager_mod.time, "monotonic", lambda: clock[0])
        real = SongManager._digest

        def slow(self_, item):
            on_disk.append(self.cached(env))
            clock[0] += 5
            return real(self_, item)

        monkeypatch.setattr(SongManager, "_digest", slow)
        music_mod.song_manager().view()
        assert on_disk == [0, 0, 1, 1, 2, 2] and self.cached(env) == 3


class TestWritesNeedLogin:
    @pytest.mark.parametrize("method, url", [
        ("post", "/api/music/manage"), ("post", "/api/music/manage/undo"), ("post", "/api/music/playlists"),
        ("patch", "/api/music/playlists/pl_1"), ("delete", "/api/music/playlists/pl_1"),
        ("post", "/api/music/playlists/pl_1/order"), ("post", "/api/music/upload"),
        ("put", "/api/music/track/library/a.mp3/metadata"), ("delete", "/api/music/track/library/a.mp3"),
        ("delete", "/api/suno/song/a.mp3")])
    def test_without_login(self, env, monkeypatch, method, url):
        need_app_packages()
        monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_ZHVtbXkuY2xlcmsuYWNjb3VudHMuZGV2JA")
        from app import create_app
        app, _ = create_app(config_override={"TESTING": True})
        app.register_blueprint(music_mod.music_bp)
        app.register_blueprint(suno_mod.suno_bp)
        assert getattr(app.test_client(), method)(url, json={}).status_code == 401


ODD_SPELLINGS = ["{area}/{name}", "{area}/{name}/.", "{area}/{name}//", "{area}//{name}",
                 "{area}/./{name}", "{area}/{name}/./", "{area}/x/../{name}"]


class TestOddSpellingsOfASongPath:
    @pytest.mark.parametrize("spelling", ODD_SPELLINGS)
    @pytest.mark.parametrize("name", ["theme.mp3", "THEME.MP3", "clip.mp4", "clip.MOV"])
    def test_save_never_writes_over(self, env, explorer, spelling, name):
        (env.library / name).write_bytes(b"ORIGINAL")
        url = "/api/workspace/file?path=" + spelling.format(area="Music", name=name)
        response = explorer.put(url, json={"content": "text"})
        assert (env.library / name).read_bytes() == b"ORIGINAL"
        if "/../" in url or "Music//" in url:  # refused outright
            assert response.status_code == 403
        else:
            used = response.get_json()["path"]
            assert used.startswith("Music/") and (env.library / used[6:]).read_bytes() == b"text"
            assert used[6:] != name

    @pytest.mark.parametrize("spelling", ODD_SPELLINGS)
    def test_delete_gives_a_name_of_its_own(self, env, explorer, spelling):
        (env.generated / "theme.mp3").write_bytes(b"ORIGINAL")
        explorer.delete("/api/workspace/file?path=" + spelling.format(area="AI-Music", name="theme.mp3"))
        [kept] = env.generated.iterdir()
        assert kept.read_bytes() == b"ORIGINAL"
        assert kept.name == "theme.mp3" or kept.name.endswith("-1.deleted")

    def test_other_files_keep_the_plain_name_while_it_is_free(self, env, explorer):
        for content in (b"one", b"two"):
            (env.library / "notes.txt").write_bytes(content)
            explorer.delete("/api/workspace/file?path=Music/notes.txt")
        assert (env.library / "notes.txt.deleted").read_bytes() == b"one"
        assert every_content(env.library) == [b"one", b"two"]

    @pytest.mark.parametrize("path", ["Canvas/x.html/.", "Canvas/x.HTML//"])
    def test_canvas_rule_uses_the_real_name(self, env, explorer, monkeypatch, tmp_path, path):
        monkeypatch.setitem(workspace_mod._WRITABLE_MAP, "Canvas", tmp_path / "canvas-pages")
        bad = "<script>localStorage.setItem('a', '1')</script>"
        assert explorer.put(f"/api/workspace/file?path={path}", json={"content": bad}).status_code == 422


class TestConversionResultNames:
    @pytest.mark.parametrize("kind, sub, ext", [("wav_convert", "wav", ".wav"),
                                                ("music_video", "video", ".mp4")])
    def test_link_is_to_the_file_saved_and_a_replay_downloads_nothing(self, env, monkeypatch, kind, sub, ext):
        folder = env.generated / sub
        folder.mkdir()
        wanted = f"tune-task1{ext}"
        (folder / f"{wanted}.1-1.deleted").write_bytes(b"ORIGINAL")  # the name is spoken for
        downloads = []

        class Answer:
            status_code, headers = 200, {}

            def iter_content(self, chunk_size=1):
                return [b"new"]

        monkeypatch.setattr(suno_mod, "_is_safe_download_url", lambda url: True)
        monkeypatch.setattr(suno_mod, "_safe_get", lambda *a, **k: (downloads.append(1), Answer())[1])
        for _ in range(2):
            url = suno_mod._save_process_result(kind, "task1", "https://x/a", src_filename="tune.mp3")
            assert url == f"/generated_music/{sub}/tune-task1-2{ext}"
            assert (folder / url.rsplit("/", 1)[1]).read_bytes() == b"new"
        assert len(downloads) == 1


class TestExplorerRefusals:
    @pytest.mark.parametrize("name", ["theme.mp3.deleted", "theme.mp3.1-1.deleted", "clip.mp4.1-1.deleted"])
    def test_deleted_song_cannot_be_deleted_again(self, env, explorer, name):
        (env.library / name).write_bytes(b"ORIGINAL")
        response = explorer.delete(f"/api/workspace/file?path=Music/{name}")
        assert response.status_code == 409 and "already deleted" in response.get_json()["error"]
        assert [p.name for p in env.library.iterdir()] == [name]

    def test_popup_can_still_restore_it(self, env, explorer):
        [song] = env.songs(1)
        [deleted] = env.do("delete", [song])["undo"]["restore"]
        explorer.delete("/api/workspace/file?path=AI-Music/" + deleted.split("/", 1)[1])
        assert env.do("restore", [deleted])["changed"] == 1

    @pytest.mark.parametrize("path", ["Music/a%00.mp3", "Music/%00", "Music/./", "Music/.", "Music"])
    def test_bad_save_path_is_a_clear_400(self, env, explorer, path):
        response = explorer.put(f"/api/workspace/file?path={path}", json={"content": "text"})
        assert response.status_code == 400 and response.get_json()["error"]
        assert list(env.library.iterdir()) == []

    def test_nul_in_a_delete_path_is_a_clear_400(self, env, explorer):
        assert explorer.delete("/api/workspace/file?path=Music/a%00.mp3").status_code == 400


def no_safe_rename(monkeypatch):
    def refused(*a, **k):
        raise PermissionError(errno.EPERM, "no links")

    monkeypatch.setattr(os, "link", refused)
    monkeypatch.setattr(manager_mod.ctypes, "CDLL", lambda *a, **k: object())


class TestPaidSongsAreNeverDropped:
    """A volume with no safe rename: a new song is still saved, or at least kept."""

    def publish(self, env, content=b"PAID"):
        return music_mod.song_manager().publish(content, "tune", "clip-1", "task-1",
                                                env.generated / "generated_metadata.json")

    def test_new_song_is_saved_by_copy_without_replacing(self, env, monkeypatch):
        (env.generated / "tune.mp3").write_bytes(b"ORIGINAL")
        no_safe_rename(monkeypatch)
        assert self.publish(env) == "tune-2.mp3"
        assert every_content(env.generated) == [b"ORIGINAL", b"PAID"]
        assert env.meta()["tune-2.mp3"]["suno_id"] == "clip-1"

    @pytest.mark.parametrize("fault", ["sync fails", "copy is short"])
    def test_kept_under_a_clear_name_when_even_the_copy_fails(self, env, monkeypatch, caplog, fault):
        no_safe_rename(monkeypatch)
        if fault == "sync fails":
            def broken(fd):
                raise OSError(errno.ENOSPC, "full")
            monkeypatch.setattr(manager_mod.os, "fsync", broken)
        else:
            monkeypatch.setattr(manager_mod.shutil, "copyfileobj", lambda src, dst: dst.write(src.read(1)))
        with pytest.raises(OSError):
            self.publish(env)
        [kept] = env.generated.iterdir()  # no half-written song beside it
        assert kept.name.startswith("unsaved-download-tune-") and kept.read_bytes() == b"PAID"
        assert str(kept) in caplog.text

    def test_sounds_and_conversions_are_saved_too(self, env, monkeypatch):
        no_safe_rename(monkeypatch)

        class Answer:
            status_code, headers = 200, {}

            def iter_content(self, chunk_size=1):
                return [b"PAID"]

        monkeypatch.setattr(suno_mod, "_is_safe_download_url", lambda url: True)
        monkeypatch.setattr(suno_mod, "_safe_get", lambda *a, **k: Answer())
        url = suno_mod._save_process_result("wav_convert", "task1", "https://x/a", src_filename="tune.mp3")
        assert (env.generated / "wav" / url.rsplit("/", 1)[1]).read_bytes() == b"PAID"

    def test_upload_is_saved_by_copy(self, env, monkeypatch):
        (env.library / "a.mp3").write_bytes(b"ORIGINAL")
        no_safe_rename(monkeypatch)
        assert upload(env, "a.mp3", b"new") == "a-2.mp3"
        assert sorted(p.name for p in env.library.iterdir()) == ["a-2.mp3", "a.mp3"]
        assert every_content(env.library) == [b"ORIGINAL", b"new"]

    def test_a_half_written_download_is_not_kept(self, env, monkeypatch):
        def full_disk(out, data):
            out.write(data[:2])
            out.flush()
            raise OSError(errno.ENOSPC, "full")

        monkeypatch.setattr(manager_mod, "_write", full_disk)
        with pytest.raises(OSError):
            self.publish(env)
        assert list(env.generated.iterdir()) == []

    @pytest.mark.parametrize("path", ["song", "conversion"])
    def test_three_retries_keep_one_copy(self, env, monkeypatch, path):
        no_safe_rename(monkeypatch)

        def full(fd):
            raise OSError(errno.ENOSPC, "full")

        monkeypatch.setattr(manager_mod.os, "fsync", full)
        for _ in range(3):
            with pytest.raises(OSError):
                if path == "song":
                    self.publish(env)
                else:
                    music_mod.song_manager().add_file(env.generated, "wav/tune.wav",
                                                      lambda out: out.write(b"PAID"), paid=True, expected=4)
        [kept] = [p for p in env.generated.rglob("*") if p.is_file()]
        assert kept.name.startswith("unsaved-download-tune-") and kept.read_bytes() == b"PAID"


class TestAPaidDownloadIsNeverLost:
    def _manager(self, env):
        return SongManager(env.library, env.generated, env.state)

    @pytest.mark.parametrize("how", ["add_file", "publish"])
    def test_kept_when_even_the_look_for_a_second_copy_fails(self, env, monkeypatch, how):
        from services import song_manager as module

        def fail(*a, **k):
            raise OSError(5, "broken storage")
        monkeypatch.setattr(module, "_claim", fail)
        monkeypatch.setattr(module, "_keep_download", fail)
        with pytest.raises(OSError):
            if how == "add_file":
                self._manager(env).add_file(env.generated, "a.mp3", lambda out: out.write(b"paid"),
                                            paid=True, expected=4)
            else:
                self._manager(env).publish(b"paid", "a", "s-a", "t-a", env.generated / "generated_metadata.json")
        assert [p.read_bytes() for p in env.generated.glob("unsaved-download-a-*.part")] == [b"paid"]

    @pytest.mark.parametrize("how", ["add_file", "publish"])
    def test_a_temporary_name_that_stays_does_not_multiply_the_song(self, env, monkeypatch, how):
        real_unlink, real_link, links = os.unlink, os.link, []

        def unlink(name, *a, **k):
            if str(name).startswith("unsaved-download-"):
                raise PermissionError(1, "not allowed")
            return real_unlink(name, *a, **k)

        def link(*a, **k):
            links.append(a)
            assert len(links) <= 3, "one name after another"
            return real_link(*a, **k)
        monkeypatch.setattr(os, "unlink", unlink)
        monkeypatch.setattr(os, "link", link)
        if how == "add_file":
            name = self._manager(env).add_file(env.generated, "a.mp3", lambda out: out.write(b"paid"),
                                               paid=True, expected=4)
        else:
            name = self._manager(env).publish(b"paid", "a", "s-a", "t-a", env.generated / "generated_metadata.json")
        assert name == "a.mp3" and len(links) == 1
        assert [p.name for p in env.generated.glob("*.mp3")] == ["a.mp3"]

    def test_another_song_of_the_same_size_is_kept_too(self, env, monkeypatch):
        def fail(*a, **k):
            raise OSError(28, "full")
        monkeypatch.setattr(manager_mod, "_claim", fail)
        for content in (b"one!", b"two!", b"one!"):
            with pytest.raises(OSError):
                self._manager(env).publish(content, "a", "s", "t", env.generated / "generated_metadata.json")
        assert every_content(env.generated) == [b"one!", b"two!"]

    def test_kept_when_the_folder_cannot_be_opened_for_a_moment(self, env, monkeypatch):
        real, calls = manager_mod.open_dir_beneath, []

        def shaky(*a, **k):
            calls.append(a)
            if len(calls) == 1:
                raise OSError(24, "too many open files")
            return real(*a, **k)

        def fail(*a, **k):
            monkeypatch.setattr(manager_mod, "open_dir_beneath", shaky)
            raise OSError(28, "full")
        monkeypatch.setattr(manager_mod, "_claim", fail)
        with pytest.raises(OSError):
            self._manager(env).publish(b"paid", "a", "s", "t", env.generated / "generated_metadata.json")
        assert calls and every_content(env.generated) == [b"paid"]


def test_uploads_in_these_tests_queue_no_cue_sheet(env, monkeypatch):
    from services import quick_cues
    queued = []
    monkeypatch.setattr(quick_cues._queue, "put_nowait", queued.append)
    monkeypatch.setattr(quick_cues, "_queued", set())
    monkeypatch.setattr(quick_cues, "_available", None)
    monkeypatch.setattr(quick_cues.threading.Thread, "start", lambda self: None)
    assert upload(env, "tune.mp3", b"audio") == "tune.mp3"
    assert queued == []

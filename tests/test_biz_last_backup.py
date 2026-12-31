"""The health answer names the newest backup from the files, also after a restart and in another worker."""
import os
import sqlite3
import threading
import time

import services.biz.last_backup as lb


def make_db(path, rows=50):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, body TEXT)")
    con.executemany("INSERT INTO records (body) VALUES (?)", [("x" * 500,)] * rows)
    con.commit()
    con.close()


def test_no_folder_and_empty_folder_give_none(tmp_path):
    assert lb.newest_backup(tmp_path / "nothing-here") is None
    assert lb.newest_backup(tmp_path) is None


def test_newest_day_is_reported_with_size_and_verified(tmp_path):
    make_db(tmp_path / "business-20261229.db")
    make_db(tmp_path / "business-20261230.db", rows=90)
    os.utime(tmp_path / "business-20261230.db", (1000, 1000))  # older on disk, but the later day wins
    got = lb.newest_backup(tmp_path)
    size = (tmp_path / "business-20261230.db").stat().st_size
    assert got == {"day": "20261230", "path": "business-20261230.db", "bytes": size, "verified": True,
                   "read_from_file": True}, "got %r" % (got,)


def test_other_files_are_not_backups(tmp_path):
    make_db(tmp_path / "business-20261230.db")
    make_db(tmp_path / "business-20261231.db.partial")
    make_db(tmp_path / "business-pre-v9.db")
    make_db(tmp_path / "business.db")
    (tmp_path / "business-20261231.db").mkdir()
    assert lb.newest_backup(tmp_path)["path"] == "business-20261230.db"


def test_a_link_is_never_followed_and_an_impossible_date_never_wins(tmp_path):
    folder = tmp_path / "backups"
    folder.mkdir()
    make_db(tmp_path / "live.db")
    make_db(folder / "business-20261230.db")
    make_db(folder / "business-20261399.db")
    (folder / "business-20261231.db").symlink_to(tmp_path / "live.db")
    (folder / "business-20270101.db").symlink_to("business-20270101.db")   # points at itself
    assert lb.newest_backup(folder)["path"] == "business-20261230.db"


def test_broken_file_is_reported_as_not_verified(tmp_path):
    (tmp_path / "business-20261230.db").write_bytes(b"this is not a database" * 400)
    got = lb.newest_backup(tmp_path)
    assert got["day"] == "20261230" and got["verified"] is False
    make_db(tmp_path / "business-20261231.db", rows=400)
    raw = bytearray((tmp_path / "business-20261231.db").read_bytes())
    raw[8192:16384] = b"\xff" * 8192
    (tmp_path / "business-20261231.db").write_bytes(raw)
    got = lb.newest_backup(tmp_path)
    assert got["day"] == "20261231" and got["verified"] is False
    (tmp_path / "business-20270101.db").write_bytes(b"")
    assert lb.newest_backup(tmp_path)["verified"] is False, "an empty file is no good backup"


def test_same_file_is_checked_once_and_a_changed_file_again(tmp_path, monkeypatch):
    p = tmp_path / "business-20261230.db"
    make_db(p)
    calls = []
    real = lb.check_file
    monkeypatch.setattr(lb, "check_file", lambda q: calls.append(str(q)) or real(q))
    for _ in range(3):
        assert lb.newest_backup(tmp_path)["verified"] is True
    assert len(calls) == 1, "check_file was called %d times for one unchanged file" % len(calls)
    p.write_bytes(b"broken now" * 900)
    os.utime(p, (2000, 2000))
    assert lb.newest_backup(tmp_path)["verified"] is False
    assert len(calls) == 2


def test_a_changed_file_with_its_old_time_is_checked_again(tmp_path):
    p = tmp_path / "business-20261230.db"
    make_db(p, rows=400)
    assert lb.newest_backup(tmp_path)["verified"] is True
    st = p.stat()
    raw = bytearray(p.read_bytes())
    raw[8192:16384] = b"\xff" * 8192
    time.sleep(0.05)
    p.write_bytes(raw)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert lb.newest_backup(tmp_path)["verified"] is False


def test_many_threads_check_one_file_once(tmp_path, monkeypatch):
    make_db(tmp_path / "business-20261230.db")
    calls, got, gate = [], [], threading.Barrier(6)
    real = lb.check_file

    def slow(path):
        calls.append(path)
        time.sleep(0.1)
        return real(path)

    monkeypatch.setattr(lb, "check_file", slow)

    def run():
        gate.wait()
        got.append(lb.newest_backup(tmp_path)["verified"])

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got == [True] * 6 and len(calls) == 1, "%d checks" % len(calls)


def test_backup_is_opened_read_only_and_nothing_is_written(tmp_path):
    p = tmp_path / "business-20261230.db"
    make_db(p)
    before = (p.read_bytes(), p.stat().st_mtime_ns)
    os.chmod(p, 0o444)
    lb.newest_backup(tmp_path)
    assert (p.read_bytes(), p.stat().st_mtime_ns) == before
    assert sorted(x.name for x in tmp_path.iterdir()) == ["business-20261230.db"]


def test_answer_is_a_copy(tmp_path):
    make_db(tmp_path / "business-20261230.db")
    lb.newest_backup(tmp_path)["verified"] = "changed by the caller"
    assert lb.newest_backup(tmp_path)["verified"] is True


def test_health_after_a_restart_and_in_another_worker(tmp_path):
    from services.biz.store import BizStore
    first = BizStore(tmp_path / "db", "tenant-a")
    try:
        assert first.health()["last_backup"] is None
        made = first.maybe_daily_backup()
        assert first.health()["last_backup"] == made, "the process that made it keeps its full answer"
        second = BizStore(tmp_path / "db", "tenant-a")
        try:
            got = second.health()["last_backup"]
            assert got["day"] == made["day"] and got["verified"] is True and got["read_from_file"] is True
        finally:
            second.close()
        make_db(tmp_path / "db" / "backups" / "business-29991231.db")
        assert first.health()["last_backup"]["day"] == "29991231", "a later backup by another worker is seen"
    finally:
        first.close()

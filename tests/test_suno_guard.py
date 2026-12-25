"""Suno spend guards (2026-11-13): section-label normaliser, fingerprint, daily cap, 3-retry rule,
and the route wiring (shadow logs only; SUNO_GUARD_MODE=enforce refuses). No network: every Suno
POST is a mock, so nothing here can spend a credit."""

import json
from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

import routes.suno as suno
from services import private_dir, suno_limit
from services import suno_guard as g

SPANISH = (
    "[Intro hablado]\nEy, que se escuche la banda!\n\n"
    "[Verso 1]\nSubele al bajo, que retumbe la cabina,\nel coro de la obra canta en la esquina\n\n"
    "[Coro]\nAqui jala la banda, aqui jala la raza\n\n"
    "[Puente]\nDe norte a sur\n\n[Pre-Coro]\nya viene\n\n[Estribillo final]\notra vez\n"
)


# ---------------------------------------------------------------- normaliser (pure)
def test_spanish_labels_become_english():
    out, changes = g.normalize_section_labels(SPANISH)
    assert "[Verse 1]" in out and "[Chorus]" in out and "[Bridge]" in out
    assert "[Pre-Chorus]" in out and "[Chorus final]" in out
    assert "[Verso" not in out and "[Coro]" not in out and "[Puente]" not in out
    assert ("[Verso 1]", "[Verse 1]") in changes and len(changes) == 5


def test_lyric_words_and_unknown_tags_untouched():
    out, _ = g.normalize_section_labels(SPANISH)
    # "coro" inside a lyric line, the spoken-intro tag and every lyric line survive byte-for-byte
    assert "el coro de la obra canta en la esquina" in out
    assert "[Intro hablado]" in out
    assert "Aqui jala la banda, aqui jala la raza" in out
    lyric_lines = [l for l in SPANISH.splitlines() if not l.startswith("[")]
    assert lyric_lines == [l for l in out.splitlines() if not l.startswith("[")]


def test_english_and_inline_brackets_untouched():
    txt = "[Verse 1]\nhello [coro] inline\n[Chorus]\n[Intro — instrumental, corto]\n"
    out, changes = g.normalize_section_labels(txt)
    assert out == txt and changes == []


def test_accents_and_case():
    out, _ = g.normalize_section_labels("[INTRODUCCIÓN]\nx\n[coro 2]\ny")
    assert out == "[Intro]\nx\n[Chorus 2]\ny"


def test_normaliser_never_raises_on_junk():
    for junk in ("", None, "[", "]]][[[", "[" + "a" * 500 + "]"):
        out, ch = g.normalize_section_labels(junk)
        assert out == junk and ch == []


def test_spanish_lyrics_now_go_custom_mode():
    """The real bug: Spanish labels failed routes/suno.py's English-only lyrics check."""
    out, _ = g.normalize_section_labels(SPANISH)
    assert "[Verse" in out          # the route's custom-mode marker now matches
    assert "[Verse" not in SPANISH  # ...and did not before


# ---------------------------------------------------------------- fingerprint + evaluate
def test_fingerprint_ignores_tags_case_accents():
    eng, _ = g.normalize_section_labels(SPANISH)
    assert g.fingerprint(SPANISH) == g.fingerprint(eng) == g.fingerprint(SPANISH.upper())
    assert g.fingerprint(SPANISH) != g.fingerprint("[Verse]\ncompletely different words here")
    assert g.fingerprint("", "Same Title") == g.fingerprint("", "same  title!")


def test_fingerprint_covers_the_whole_text():
    head = "[Verse]\n" + "same opening line over and over " * 8   # well past 160 significant chars
    v1, v2 = head + "\nfirst ending", head + "\nsecond ending"
    assert g.fingerprint(v1) != g.fingerprint(v2)                  # a revision is not a retry
    assert g.fingerprint(v1) == g.fingerprint(v1.upper() + "  !")  # a resubmit still is
    assert g.fingerprint_legacy(v1) == g.fingerprint_legacy(v2)    # old rule, kept for old log rows


def test_load_submissions_uses_legacy_fp_only_for_rows_without_one(tmp_path):
    p = tmp_path / "suno-task-log.jsonl"
    text = "long prompt " * 30
    base = {"ts": "2026-11-11T13:00:00+00:00", "event": "submitted", "op": "song", "prompt": text}
    p.write_text(json.dumps({**base, "task_id": "old"}) + "\n"
                 + json.dumps({**base, "task_id": "new", "fp": "logged"}) + "\n")
    fps = {s["task_id"]: s["fp"] for s in g.load_submissions(p)}
    assert fps == {"old": g.fingerprint_legacy(text), "new": "logged"}


def _rows(n, fp, start, step=120):
    return [{"ts": start + i * step, "op": "song", "task_id": f"t{i}", "fp": fp} for i in range(n)]


T0 = datetime(2026, 11, 11, 13, 0, tzinfo=timezone.utc).timestamp()


def test_retry_rule_flags_the_fourth_take_only():
    fp = "abc"
    for n, expect in ((0, False), (1, False), (2, False), (3, True)):
        v = g.evaluate(_rows(n, fp, T0), op="song", fp=fp, now=T0 + 3600)
        assert v["would_block"] is expect, (n, v)
    assert "retry-rule" in g.evaluate(_rows(3, fp, T0), op="song", fp=fp, now=T0 + 3600)["reasons"][0]


def test_retry_window_expires():
    v = g.evaluate(_rows(3, "abc", T0), op="song", fp="abc", now=T0 + 7 * 3600)
    assert v["would_block"] is False


def test_daily_cap_flags_the_seventh():
    prior = [{"ts": T0 + i * 60, "op": "song", "task_id": f"t{i}", "fp": f"f{i}"} for i in range(6)]
    assert g.evaluate(prior[:5], op="song", fp="new", now=T0 + 3600)["would_block"] is False
    v = g.evaluate(prior, op="song", fp="new", now=T0 + 3600)
    assert v["would_block"] is True and v["day_count"] == 6 and "daily-cap" in v["reasons"][0]


def test_daily_cap_resets_at_utc_midnight():
    prior = [{"ts": T0 + i * 60, "op": "song", "task_id": f"t{i}", "fp": f"f{i}"} for i in range(8)]
    tomorrow = datetime(2026, 11, 12, 0, 5, tzinfo=timezone.utc).timestamp()
    assert g.evaluate(prior, op="song", fp="new", now=tomorrow)["would_block"] is False


def test_owner_confirmed_clears_but_is_recorded():
    v = g.evaluate(_rows(5, "abc", T0), op="song", fp="abc", now=T0 + 3600, owner_confirmed=True)
    assert v["would_block"] is False and v["reasons"] and "[owner_confirmed]" in v["reasons"][0]


def test_sfx_never_counts_or_blocks():
    v = g.evaluate(_rows(20, "abc", T0), op="sfx", fp="abc", now=T0 + 3600)
    assert v["would_block"] is False


def test_mode_flag(monkeypatch):
    monkeypatch.delenv("SUNO_GUARD_MODE", raising=False)
    assert g.mode() == "shadow"
    monkeypatch.setenv("SUNO_GUARD_MODE", "ENFORCE")
    assert g.mode() == "enforce"
    monkeypatch.setenv("SUNO_GUARD_MODE", "yes please")
    assert g.mode() == "shadow"


def test_load_submissions_dedupes_and_filters(tmp_path):
    p = tmp_path / "suno-task-log.jsonl"
    rows = [
        {"ts": "2026-11-11T13:00:00+00:00", "event": "submitted", "op": "song", "task_id": "a", "prompt": "x"},
        {"ts": "2026-11-11T13:00:00+00:00", "event": "submitted", "op": "song", "task_id": "a", "prompt": "x"},
        {"ts": "2026-11-11T13:01:00+00:00", "event": "submitted", "op": "sfx", "task_id": "b"},
        {"ts": "2026-11-11T13:02:00+00:00", "event": "clip", "task_id": "a"},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    subs = g.load_submissions(p)
    assert [s["task_id"] for s in subs] == ["a"]
    assert g.load_submissions(tmp_path / "missing.jsonl") == []


# ---------------------------------------------------------------- route wiring (mocked Suno)
@pytest.fixture(scope="module")
def client():
    from flask import Flask
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(suno.suno_bp)
    return app.test_client()


@pytest.fixture
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(suno, "SUNO_API_KEY", "test-key")
    monkeypatch.setattr(suno, "GENERATED_MUSIC_DIR", tmp_path)
    monkeypatch.setattr(private_dir, "PRIVATE_DIR", tmp_path / "private")   # the limit keeps its own count there
    # its song count needs a folder mounted from the host; here a made-up mount table says so
    (tmp_path / "count").mkdir(mode=0o700)
    (tmp_path / "mountinfo").write_text(f"30 22 8:1 /kept {tmp_path}/count rw - ext4 /dev/made-up rw\n")
    monkeypatch.setenv("SUNO_COUNT_DIR", str(tmp_path / "count"))
    monkeypatch.setattr(suno_limit, "MOUNTINFO", str(tmp_path / "mountinfo"))
    monkeypatch.delenv("SUNO_GUARD_MODE", raising=False)
    del suno.failed_songs_queue[:]
    yield tmp_path
    del suno.failed_songs_queue[:]


def _ok(task):
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = {"code": 200, "msg": "success", "data": {"taskId": task}}
    r.text = "{}"
    return r


def _post(client, n, **extra):
    calls = []
    def fake(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return _ok(f"task-{len(calls)}-{n}")
    with patch.object(suno.http_requests, "post", side_effect=fake):
        r = client.post("/api/suno", json={"action": "generate", "prompt": SPANISH,
                                           "title": "Mi Cancion", "style": "cumbia", **extra})
    return r, calls


def test_spanish_lyrics_submit_in_custom_mode_with_title(client, clean):
    r, calls = _post(client, 0)
    assert r.get_json()["action"] == "generating"
    sent = calls[0]
    assert sent["customMode"] is True and sent["title"] == "Mi Cancion"
    assert "[Verse 1]" in sent["prompt"] and "[Verso 1]" not in sent["prompt"]
    assert "el coro de la obra canta en la esquina" in sent["prompt"]
    row = json.loads((clean / "suno-task-log.jsonl").read_text().splitlines()[0])
    assert row["fp"] == g.fingerprint(SPANISH)          # switches off: the id the app logs today


def test_shadow_mode_logs_but_never_refuses(client, clean):
    statuses = [_post(client, i)[0].status_code for i in range(5)]
    assert statuses == [200] * 5                      # 5 takes all went through
    log = [json.loads(l) for l in (clean / "suno-guard-log.jsonl").read_text().splitlines()]
    assert [r["retry_count"] for r in log] == [3, 4]   # takes 4 and 5 flagged
    assert all(r["mode"] == "shadow" and r["would_block"] for r in log)


def test_enforce_mode_refuses_the_fourth_take(client, clean, monkeypatch):
    monkeypatch.setenv("SUNO_GUARD_MODE", "enforce")
    monkeypatch.setenv("SUNO_REPEAT_RULE", "enforce")    # the repeat rule has its own switch now
    for i in range(3):
        assert _post(client, i)[0].status_code == 200
    r, calls = _post(client, 3)
    assert r.status_code == 429 and calls == []       # Suno was never called
    body = r.get_json()
    assert body["action"] == "error" and body["guard"] == "suno-spend"
    assert "same request" in body["response"] and "does not help" in body["facts"]
    r2, calls2 = _post(client, 4, owner_confirmed=True)
    assert r2.status_code == 429 and calls2 == []      # the agent's claim counts for nothing


def test_guard_fault_refuses_a_client_and_allows_our_own(client, clean, monkeypatch):
    monkeypatch.setenv("SUNO_GUARD_MODE", "enforce")
    monkeypatch.setattr(g, "evaluate", MagicMock(side_effect=RuntimeError("boom")))
    assert _post(client, 0)[0].status_code == 429
    monkeypatch.setattr(suno, "_RECEIPT_TENANT", "test-dev")
    assert _post(client, 1)[0].status_code == 200


# ---------------------------------------------------------------- the log cannot push songs out of the server's count
def _count_rows(prefix, n, ts):
    return [{'ts': ts, 'op': 'song', 'task_id': f'{prefix}-{i}', 'rfp': ''} for i in range(n)]


def _own_songs(now, n=6):
    for r in _count_rows('own', n, now - 60):
        assert suno_limit.count_add(now, r)


def _own_left(now):
    return sum(r['task_id'].startswith('own-') for r in suno_limit._count_read(now))


def test_a_flooded_log_does_not_push_out_counted_songs(clean):
    now = 1_800_000_000.0
    _own_songs(now)
    refused = 0
    for flood in range(6):
        try:
            suno_limit.count_check(now, _count_rows(f'fake{flood}', 1000, now - 86400))
        except ValueError:
            refused += 1
    assert refused == 5                      # the first fits, the rest are "cannot check", not a silent cut
    assert _own_left(now) == 6
    assert sum(r['task_id'].startswith('own-') for r in suno_limit.count_check(now, [])) == 6
    assert len(suno_limit._count_read(now)) <= suno_limit.COUNT_KEEP_ROWS


def test_a_full_count_still_takes_new_songs_and_then_refuses(clean):
    now = 1_800_000_000.0
    _own_songs(now)
    fill = suno_limit.COUNT_KEEP_ROWS - 6
    suno_limit.count_check(now, _count_rows('fake', fill, now - 86400))
    assert suno_limit.count_add(now, _count_rows('own-late', 1, now)[0])
    assert _own_left(now) == 7
    with pytest.raises(ValueError):
        suno_limit.count_check(now, [])


def test_a_flood_wears_off(clean):
    now = 1_800_000_000.0
    suno_limit.count_check(now, _count_rows('fake', 1500, now - 3600))
    suno_limit.count_check(now, _count_rows('late', 400, now + 90 * 86400))     # dated far ahead
    later = now + 3 * 86400
    _own_songs(later)
    rows = suno_limit.count_check(later, _count_rows('new', 1000, later - 60))
    assert len(rows) == suno_limit.COUNT_KEEP_ROWS
    assert sum(r['task_id'].startswith(('own-', 'new-')) for r in rows) == 1006


def test_a_short_list_is_never_cut_by_age(clean):
    now = 1_800_000_000.0
    _own_songs(now)
    assert _own_left(now + 30 * 86400) == 6      # a clock that jumps ahead drops nothing


def test_flood_through_the_route_gives_no_extra_song(client, clean, monkeypatch):
    monkeypatch.setenv('SUNO_GUARD_MODE', 'enforce')
    monkeypatch.setattr(suno, '_RECEIPT_TENANT', 'acct-a')
    monkeypatch.setattr('services.suno_client_guard.check', lambda a: None)
    # Fixed midday UTC, not the real time: the flooded rows are dated a day
    # before "now", and the first orders must all land on the same UTC day.
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(suno, 'time', SimpleNamespace(time=lambda: now, sleep=lambda s: None))
    monkeypatch.setattr(suno, '_guard_inflight', {})
    n = [0]

    def order():
        n[0] += 1
        with patch.object(suno.http_requests, 'post', return_value=_ok(f'real-{n[0]}')):
            return client.post('/api/suno', json={'action': 'generate', 'prompt': f'unique words number {n[0]}',
                                                  'title': f't{n[0]}'}).status_code

    got = [order() for _ in range(8)]
    assert got.count(200) == 6
    log = clean / 'suno-task-log.jsonl'
    day = datetime.fromtimestamp(now - 86400, timezone.utc).isoformat(timespec='seconds')
    for name in 'abc':
        log.write_text(''.join(json.dumps({'ts': day, 'event': 'submitted', 'op': 'song', 'task_id': f'{name}-{i}',
                                           'fp': 'x'}) + '\n' for i in range(1000)))
        assert order() != 200
    log.write_text('')
    assert 200 not in [order() for _ in range(8)]


# ---------------------------------------------------------------- what the server takes from the log into its own count
@pytest.fixture
def account(client, clean, monkeypatch):
    """A switched-on client account, a clock the test sets, and order() -> HTTP status."""
    # Fixed midday UTC, not the real time: rows dated a little before "now" (now - 60)
    # must stay on the same UTC day, or the daily-cap count drops them after midnight.
    clock, made = [datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc).timestamp()], [0]
    monkeypatch.setenv('SUNO_GUARD_MODE', 'enforce')
    monkeypatch.setattr(suno, '_RECEIPT_TENANT', 'acct-a')
    monkeypatch.setattr(suno, 'time', SimpleNamespace(time=lambda: clock[0], sleep=lambda s: None))
    monkeypatch.setattr('services.suno_client_guard.check', lambda a: None)
    monkeypatch.setattr(suno, '_guard_inflight', {})

    def order():
        made[0] += 1
        with patch.object(suno.http_requests, 'post', return_value=_ok(f'acct-{made[0]}')):
            return client.post('/api/suno', json={'action': 'generate', 'prompt': f'other words number {made[0]}',
                                                  'title': f't{made[0]}'}).status_code

    return SimpleNamespace(clock=clock, order=order, log=clean / 'suno-task-log.jsonl')


def _log_text(ids_and_times):
    return ''.join(json.dumps({'ts': datetime.fromtimestamp(t, timezone.utc).isoformat(timespec='seconds'),
                               'event': 'submitted', 'op': 'song', 'task_id': i, 'fp': 'x'}) + '\n'
                   for i, t in ids_and_times)


def test_log_rows_dated_ahead_lock_only_while_they_are_in_the_log(account):
    now = account.clock[0]
    account.log.write_text(_log_text((f'ahead-{d}-{i}', now + d * 86400) for d in range(1, 151) for i in range(6)))
    assert account.order() == 429                    # counted from the log while they are there
    account.log.write_text('')
    assert account.order() == 200                    # none of them went into the server's own count
    for days in (1, 30, 149):
        account.clock[0] = now + days * 86400
        assert account.order() == 200, days


def test_only_a_row_a_little_ahead_of_the_clock_is_taken_in(clean):
    now = 1_800_000_000.0
    logged = [_count_rows(name, 1, now + ahead)[0] for name, ahead in (('near', 60), ('edge', 300), ('far', 301))]
    assert [r['task_id'] for r in suno_limit.count_check(now, logged)] == ['near-0', 'edge-0']


def test_server_songs_keep_counting_when_the_clock_moves(account):
    now = account.clock[0]
    assert [account.order() for _ in range(6)] == [200] * 6
    account.log.write_text('')
    account.clock[0] = now - 3 * 86400               # set back
    assert account.order() == 429


def test_songs_ordered_while_the_clock_was_ahead_still_count(account):
    now = account.clock[0]
    account.clock[0] = now + 40 * 86400              # jumped ahead
    assert [account.order() for _ in range(6)] == [200] * 6
    account.log.write_text('')
    account.clock[0] = now                           # right again
    assert account.order() == 429


def test_long_log_strings_are_shortened_without_merging_or_doubling_songs(clean):
    now = 1_800_000_000.0
    long = 'x' * 200_000
    logged = [{'ts': now - 60, 'op': 'song', 'task_id': long + end, 'rfp': long} for end in ('a', 'b')]
    for _ in range(3):
        rows = suno_limit.count_check(now, logged)
        assert len(rows) == len({r['task_id'] for r in rows}) == 2
    assert (clean / 'count' / 'songs.json').stat().st_size < 2000


def test_a_count_file_already_holding_long_strings_is_shortened(clean):
    now = 1_800_000_000.0
    row = {'ts': now - 60, 'op': 'song', 'task_id': 'y' * 100_000, 'rfp': 'z' * 100_000}
    (clean / 'count' / 'songs.json').write_text(json.dumps([row]))
    assert len(suno_limit.count_check(now, [row])) == 1
    assert (clean / 'count' / 'songs.json').stat().st_size < 1000


def test_a_long_log_id_still_finds_its_server_row(account):
    now = account.clock[0]
    account.log.write_text(_log_text(('q' * 500 + str(i), now - 60) for i in range(6)))
    assert account.order() == 429                    # taken into the count
    account.clock[0] = now - 3 * 86400
    assert account.order() == 429                    # set back: they count for 24 h from here
    account.clock[0] += 25 * 3600
    assert account.order() == 200                    # then on their own date, for the log's copy too


def test_a_full_count_drops_the_oldest_rows_first(clean):
    now = 1_800_000_000.0
    for i in range(10):
        assert suno_limit.count_add(now, _count_rows(f'old{i}', 1, now - 3 * 86400 - i)[0])
    fresh = suno_limit.COUNT_KEEP_ROWS - 5
    ids = {r['task_id'] for r in suno_limit.count_check(now, _count_rows('new', fresh, now - 60))}
    assert [i for i in range(10) if f'old{i}-0' in ids] == [0, 1, 2, 3, 4]


def test_a_row_dated_ahead_grows_old_from_when_it_was_first_seen(clean):
    now = 1_800_000_000.0
    for r in _count_rows('ahead', 5, now + 10 * 86400):     # ordered while the clock had jumped ahead
        assert suno_limit.count_add(now, r)
    suno_limit.count_check(now, [])
    later = now + 3 * 86400
    rows = suno_limit.count_check(later, _count_rows('new', suno_limit.COUNT_KEEP_ROWS, later - 60))
    assert len(rows) == suno_limit.COUNT_KEEP_ROWS
    assert not any(r['task_id'].startswith('ahead') for r in rows)


def test_a_song_whose_count_write_failed_is_still_counted(clean, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(suno_limit, '_unsaved', [])
    with monkeypatch.context() as m:
        m.setattr(suno_limit, '_count_save', MagicMock(side_effect=OSError('full')))
        assert suno_limit.count_add(now, _count_rows('own', 1, now)[0]) is False
    assert _own_left(now) == 1
    assert len(suno_limit.count_check(now, [])) == 1
    assert suno_limit._unsaved == [] and _own_left(now) == 1


def test_a_torn_log_line_is_not_taken_into_the_count(clean):
    now = 1_800_000_000.0
    assert suno_limit.count_check(now, [{'ts': now - 60, 'op': 'song', 'task_id': 'broken-3', 'rfp': ''}]) == []

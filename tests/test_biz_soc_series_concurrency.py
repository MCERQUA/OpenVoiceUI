"""pack:social repeating posts: two workers at once, and a write lost half way (review rounds 409 / 410).

The design under test (services/biz/packs/social.py, "ONE WRITE TRANSACTION PER STEP"): a repeat's turn is identified
by (series, window); opening it (post, version, link, the owner's approval AND its soc_approved event, the series
pointer) is ONE write transaction, decided after re-reading the series under the db write lock. So:
  - a second worker's tick that arrives while the first is opening the window waits, then ADOPTS that post (never a
    second approved post for the same window);
  - a pause that arrives meanwhile waits, then withdraws that post (never an approved post behind a paused repeat);
  - a write that fails half way rolls the whole step back (never an approval without its event, never a post without
    its version), and the next tick or pause repairs whatever an older engine left behind.

A second WORKER is a second app on the same business.db (its own BizStore and connections), run on its own thread
and started at the deterministic point where the first worker is about to insert the post. Synthetic tenants only.
"""
import json
import sqlite3
import threading
import time

import pytest

from services.biz.packs import social as _soc
from services.biz.store import BizStore
from tests.test_biz_soc_pack import (S, SocContainer, _all_three_platforms_allowed, _get, _owner_series,  # noqa: F401
                                     clerk, clock, platform, world)


def _tick(c):
    r = c.agent('POST', f'{S}/series/tick', json={})
    assert r.status_code == 200, r.get_json()
    j = r.get_json()
    return j['opened'], len(j['errors'])


def _series_posts(c, sid):
    r = c.owner('GET', f'{S}/posts')
    assert r.status_code == 200, r.get_json()             # the posts list always reads (never 500 version_missing)
    return [p for p in r.get_json()['posts'] if p.get('series') == sid]


def _approved(c, sid):
    return [p for p in _series_posts(c, sid) if p['state'] == 'approved']


def _second_worker(c, tmp_path, platform, clerk):  # noqa: F811
    """Another worker of the same business: its own app, store and SQLite connections on the SAME business.db."""
    return SocContainer(c.tenant, tmp_path / 'clients', platform, clerk)


def _at_post_insert(monkeypatch, sid, during):
    """Run `during()` the first time a turn of series `sid` is about to be inserted. Returns the call log."""
    create, log = BizStore.create, []

    def interleaved(self, collection, data, **kw):
        if collection == _soc.POST and data.get('series') == sid and not log:
            log.append('insert')
            log.append(during())
        return create(self, collection, data, **kw)
    monkeypatch.setattr(BizStore, 'create', interleaved)
    return log


def _in_thread(fn):
    """Start fn on its own thread; give it the time to finish (old engine) or to block on the write lock (new)."""
    box = {}

    def run():
        box['result'] = fn()
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(1.5)
    return t, box


# ── 409 finding 1: a second worker's tick between the reservation and the insert ────────────────────────────────
def test_series_second_workers_tick_mid_open_adopts_the_one_post(world, clock, monkeypatch, tmp_path, platform, clerk):  # noqa: F811
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    w = _second_worker(a, tmp_path, platform, clerk)
    with a.inside():                                      # one env for both workers' threads
        threads = []
        log = _at_post_insert(monkeypatch, s['id'], lambda: threads.append(_in_thread(lambda: _tick(w))) or 'started')
        first = _tick(a)
        t, box = threads[0]
        t.join(30)
        assert not t.is_alive()
        second = box['result']
        after = _tick(a)
        approved = _approved(a, s['id'])
        card = a.owner('GET', f"{S}/series/{s['id']}").get_json()
    w.close()
    assert log == ['insert', 'started']
    assert len(approved) == 1                              # ONE owner-approved post for the window, never two
    assert first == (1, 0) and second == (0, 0) and after == (0, 0)   # the waiting worker opened nothing, no errors
    assert card['next']['post'] == approved[0]['id'] and card['state'] == 'active'
    assert _get(a, approved[0]['id'])['verdict']['verdict'] == 'OWNER-APPROVED'
    assert len(_series_posts(a, s['id'])) == 1


# ── 409 finding 2: a pause (another worker) between the reservation and the insert ───────────────────────────────
def test_series_pause_mid_open_leaves_no_approved_post_behind(world, clock, monkeypatch, tmp_path, platform, clerk):  # noqa: F811
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    w = _second_worker(a, tmp_path, platform, clerk)
    path = f"{S}/series/{s['id']}/state"
    with a.inside():
        threads = []

        def pause():
            r = w.owner('POST', path, json={'state': 'paused'})
            return r.status_code, r.get_json().get('state')
        _at_post_insert(monkeypatch, s['id'], lambda: threads.append(_in_thread(pause)) or 'started')
        _tick(a)
        t, box = threads[0]
        t.join(30)
        assert not t.is_alive()
        paused = box['result']
        later = [_tick(a), _tick(a)]
        approved = _approved(a, s['id'])
        posts = _series_posts(a, s['id'])
        card = a.owner('GET', f"{S}/series/{s['id']}").get_json()
    w.close()
    assert paused == (200, 'paused')
    assert approved == []                                 # nothing approved behind a paused repeat
    assert all(p['state'] == 'withdrawn' for p in posts)   # what the opening made was taken back, kept (never deleted)
    assert card['state'] == 'paused' and card['next'] is None and later == [(0, 0), (0, 0)]
    for p in posts:
        assert _get(a, p['id'])['verdict']['verdict'] == 'NOT-APPROVED'


# ── a re-entrant write on the SAME thread (gpt's literal fixture) is refused at once, not self-deadlocked ─────────
@pytest.mark.parametrize('during', ['tick', 'pause'])
def test_series_reentrant_write_on_the_same_thread_is_refused_and_nothing_is_orphaned(world, clock, monkeypatch, during):
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    path = f"{S}/series/{s['id']}/state"

    def nested():
        if during == 'tick':
            r = a.agent('POST', f'{S}/series/tick', json={})
            return r.status_code, r.get_json()['opened'], len(r.get_json()['errors'])
        r = a.owner('POST', path, json={'state': 'paused'})
        return r.status_code, r.get_json().get('code')
    log = _at_post_insert(monkeypatch, s['id'], nested)
    t0 = time.monotonic()
    first = _tick(a)
    took = time.monotonic() - t0
    approved = _approved(a, s['id'])
    card = a.owner('GET', f"{S}/series/{s['id']}").get_json()
    assert took < 10                                       # not a 30 s wait on its own write lock
    # the nested request could not run inside the first one's transaction: it says so and changes nothing
    assert log[1] == ((200, 0, 1) if during == 'tick' else (503, 'write_in_progress'))
    assert first == (1, 0) and card['state'] == 'active'  # the pause did NOT happen, so the repeat still owns its post
    assert len(approved) == 1 and card['next']['post'] == approved[0]['id']
    assert _get(a, approved[0]['id'])['verdict']['verdict'] == 'OWNER-APPROVED'


# ── 410 finding 1: the approval event write fails, then a retry ───────────────────────────────────────────────────
def test_series_lost_approval_event_rolls_the_whole_opening_back_then_retry_is_owner_approved(world, clock, monkeypatch):
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    note, fails = BizStore.note_activity, []

    def flaky(self, *args, **kw):
        if kw.get('type_') == 'soc_approved' and not fails:
            fails.append(1)
            raise sqlite3.OperationalError('one activity failure')
        return note(self, *args, **kw)
    monkeypatch.setattr(BizStore, 'note_activity', flaky)
    assert _tick(a) == (0, 1) and fails == [1]
    assert _series_posts(a, s['id']) == []                 # nothing half-made: no "approved" post without its event
    assert _tick(a) == (1, 0)
    assert _tick(a) == (0, 0)
    card = a.owner('GET', f"{S}/series/{s['id']}").get_json()
    occ = _get(a, card['next']['post'])
    assert occ['state'] == 'approved' and occ['verdict']['verdict'] == 'OWNER-APPROVED'
    assert len(_series_posts(a, s['id'])) == 1


def test_series_approval_marked_without_its_event_is_reconciled_on_the_next_tick(world, clock, monkeypatch):
    """What an older engine could leave (state approved, event lost, committed): the next tick puts the post back to
    waiting and applies the repeat's approval again WITH its event; it never reports an approval the verdict refuses."""
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    note, dropped = BizStore.note_activity, []

    def lossy(self, *args, **kw):
        if kw.get('type_') == 'soc_approved' and not dropped:
            dropped.append(1)
            return None                                    # the event silently never lands
        return note(self, *args, **kw)
    monkeypatch.setattr(BizStore, 'note_activity', lossy)
    assert _tick(a) == (1, 0) and dropped == [1]
    pid = a.owner('GET', f"{S}/series/{s['id']}").get_json()['next']['post']
    before = _get(a, pid)
    assert before['state'] == 'approved' and before['verdict']['verdict'] == 'NOT-APPROVED'   # the divergence
    assert _tick(a) == (0, 0)
    occ = _get(a, pid)
    assert occ['state'] == 'approved' and occ['verdict']['verdict'] == 'OWNER-APPROVED'
    types = [e['type'] for e in a.owner('GET', f'{S}/posts/{pid}/timeline').get_json()['events']]
    assert types.count('soc_approved') == 1


# ── 410 finding 2: the version write fails, then a pause ──────────────────────────────────────────────────────────
def test_series_lost_version_then_pause_reads_cleanly(world, clock, monkeypatch):
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    create, fails = BizStore.create, []

    def flaky(self, collection, data, **kw):
        if collection == _soc.VERSION and data.get('post') and not fails:
            fails.append(1)
            raise sqlite3.OperationalError('one version failure')
        return create(self, collection, data, **kw)
    monkeypatch.setattr(BizStore, 'create', flaky)
    assert _tick(a) == (0, 1) and fails == [1]
    assert _series_posts(a, s['id']) == []                 # no post without its version was left behind
    r = a.owner('POST', f"{S}/series/{s['id']}/state", json={'state': 'paused'})
    assert r.status_code == 200 and r.get_json()['state'] == 'paused'
    assert [_tick(a), _tick(a)] == [(0, 0), (0, 0)]
    assert a.owner('GET', f'{S}/posts').status_code == 200
    assert a.owner('GET', f"{S}/series/{s['id']}").get_json()['next'] is None


def test_series_turn_left_without_its_version_is_repaired_by_the_pause(world, clock):
    """A version-less turn an older engine committed: the pause gives it back its version before withdrawing it, so
    the pause's 200 and the posts list agree (never 200 paused, then 500 version_missing)."""
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    assert _tick(a) == (1, 0)
    pid = a.owner('GET', f"{S}/series/{s['id']}").get_json()['next']['post']
    con = sqlite3.connect(a.db_dir / 'business.db')
    data = json.loads(con.execute('SELECT data FROM records WHERE id = ?', (pid,)).fetchone()[0])
    data.pop('current_version_id')
    con.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), pid))
    con.commit()
    con.close()
    # A broken turn remains visible, but listing it must not silently repair it or confer approval.
    [broken] = _series_posts(a, s['id'])
    assert broken['id'] == pid and broken['read_only'] and broken['current_version'] is None
    assert broken['view'] == 'problems' and broken['effective_state'] == 'failed'
    detail = a.owner('GET', f'{S}/posts/{pid}')
    assert detail.status_code == 500 and detail.get_json()['code'] == 'version_missing'
    r = a.owner('POST', f"{S}/series/{s['id']}/state", json={'state': 'paused'})
    assert r.status_code == 200 and r.get_json()['state'] == 'paused'
    posts = _series_posts(a, s['id'])
    assert posts[0]['id'] == pid and posts[0]['current_version'] == data['current_version']
    assert not posts[0].get('read_only')
    assert [p['state'] for p in posts] == ['withdrawn']
    assert _get(a, pid)['verdict']['verdict'] == 'NOT-APPROVED'


# ── 453 finding 1: reroll / a hand-picked date after the week rolled over, before the tick ───────────────────────
@pytest.mark.parametrize('how', ['reroll', 'manual'])
def test_series_reroll_after_the_window_rolled_over_acts_on_this_windows_post(world, clock, how):
    from datetime import timedelta as _td
    from tests.test_biz_soc_pack import NOW
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    assert _tick(a) == (1, 0)
    last_week = a.owner('GET', f"{S}/series/{s['id']}").get_json()['next']['post']
    clock['now'] = NOW + _td(days=7)                       # the next window (Dec 23-29); no tick has run yet
    body = {} if how == 'reroll' else {'scheduled_at': '2026-12-25T12:00:00Z'}
    r = a.owner('POST', f"{S}/series/{s['id']}/reroll", json=body)
    assert r.status_code == 200, r.get_json()
    card = r.get_json()
    assert card['window']['start'] == '2026-12-23'
    nxt = card['next']['post']
    assert nxt != last_week                                # last week's post is never moved into this week
    con = sqlite3.connect(a.db_dir / 'business.db')
    rows = {i: json.loads(d) for i, d in con.execute(
        "SELECT id, data FROM records WHERE collection = 'soc_post' AND json_extract(data, '$.series') = ?", (s['id'],))}
    con.close()
    assert rows[nxt]['series_window'] == '2026-12-23' and rows[last_week]['series_window'] == '2026-12-16'
    assert rows[last_week]['scheduled_at'] < '2026-12-23'  # it keeps its own week's date
    assert _tick(a) == (0, 0) and len(rows) == 2           # the tick adopts this week's post, never a third


# ── 453 finding 2: remix with no next post, the change-request write fails ────────────────────────────────────────
def test_series_remix_interrupted_leaves_no_approved_post_and_no_pointer(world, clock, monkeypatch):
    a = world['a']
    _p, s = _owner_series(a, pick='fixed', day=4)
    create, fails = BizStore.create, []

    def flaky(self, collection, data, **kw):
        if collection == _soc.REQUEST and not fails:
            fails.append(1)
            raise sqlite3.OperationalError('one interruption during the change request')
        return create(self, collection, data, **kw)
    monkeypatch.setattr(BizStore, 'create', flaky)
    path = f"{S}/series/{s['id']}/remix-next"
    try:
        status = a.owner('POST', path, json={'notes': 'Change this post before publishing'}).status_code
    except sqlite3.OperationalError:
        status = 'raised'
    assert fails == [1] and status != 200
    assert _series_posts(a, s['id']) == []                 # nothing committed: no approved post, no pointer
    assert a.owner('GET', f"{S}/series/{s['id']}").get_json()['next'] is None
    r = a.owner('POST', path, json={'notes': 'Change this post before publishing'})   # the retry, whole
    assert r.status_code == 200, r.get_json()
    occ = _get(a, r.get_json()['post'])
    assert occ['state'] == 'changes_requested' and occ['verdict']['verdict'] == 'NOT-APPROVED'
    assert len(_series_posts(a, s['id'])) == 1

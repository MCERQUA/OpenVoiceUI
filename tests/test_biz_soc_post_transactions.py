"""A failed social action must leave every record and event as it was before the request.

Use actual routes and independent SQLite snapshots. Bulk approval preserves per-item outcomes.
All businesses, data and provider receipts are synthetic.
"""
import contextlib
import io
import json
import sqlite3
import threading

import pytest

from services.biz.packs import social
from services.biz.schema import SchemaError
from services.biz.store import BizStore, _TX_HELD
from tests.test_biz_soc_pack import (B, KEY, PNG, PZ, S, SRC, SocContainer, _age_approvals,
                                     _all_three_platforms_allowed, _approve, _get, _new, _ready_bundle,
                                     _settings, clerk, platform, world)  # noqa: F401


def _snapshot(c):
    with contextlib.closing(sqlite3.connect(c.db_dir / 'business.db')) as db:
        return (db.execute("SELECT * FROM records WHERE collection LIKE 'soc_%' ORDER BY id").fetchall(),
                db.execute("SELECT * FROM activity WHERE collection LIKE 'soc_%' ORDER BY id").fetchall())


def _lose_event(monkeypatch, event, post_id=None):
    note = BizStore.note_activity
    failed = []

    def fail_once(self, **kw):
        if not failed and kw['type_'] == event and (post_id is None or kw['record_id'] == post_id):
            failed.append(event)
            raise SchemaError(503, 'write_interrupted', 'Synthetic interruption')
        return note(self, **kw)

    monkeypatch.setattr(BizStore, 'note_activity', fail_once)
    return failed


@pytest.mark.parametrize('action,event', [
    ('create', 'soc_created'), ('create+send', 'soc_sent'), ('send', 'soc_sent'),
    ('approve', 'soc_approved'), ('unapprove', 'soc_unapproved'), ('reject', 'soc_rejected'),
    ('request-changes', 'soc_changes_requested'), ('image-request', 'soc_image_request'),
    ('edit', 'soc_version_added'), ('edit+approve', 'soc_approved'), ('media', 'soc_version_added'),
    ('schedule', 'soc_rescheduled'), ('clear', 'soc_date_cleared'), ('comment', 'soc_comment_added'),
    ('withdraw', 'soc_withdrawn'), ('restore', 'soc_restored'), ('reuse', 'soc_created'),
    ('remix', 'soc_changes_requested'), ('release', 'soc_released'), ('settings', 'soc_settings_changed'),
    ('settings-update', 'soc_settings_changed'), ('postiz', 'soc_postiz_draft'),
    ('postiz-sync', 'soc_postiz_synced'),
])
def test_failure_of_final_event_rolls_back_the_action_and_retry_succeeds(world, monkeypatch, action, event):
    a = world['a']
    method, submit, ok = 'POST', a.owner, 200
    if action in ('postiz', 'postiz-sync'):
        a.extra_env['SOC_POSTIZ_DRAFT_TENANTS'] = a.tenant
        p, bundle = _ready_bundle(a)
        submit = a.agent
        path = f"{S}/posts/{p['id']}/postiz"
        body = dict(mode='draft', content_hash=bundle['content_hash'], postiz=PZ, source=SRC)
        if action == 'postiz-sync':
            assert submit(method, path, json=body).status_code == 200
            path += '-sync'
            body = dict(postiz_post_id=PZ['postiz_post_ids'][0], postiz_state='QUEUE', source=SRC)
    elif action.startswith('settings'):
        if action == 'settings-update':
            assert _settings(a, pause_all=True).status_code == 200
        path, method = f'{S}/settings', 'PUT'
        body = dict(pause_all=action == 'settings', record_version=a.owner('GET', path).get_json()['record_version'])
    elif action.startswith('create'):
        path, body, ok = f'{S}/posts', dict(title='New', send=action == 'create+send'), 201
    else:
        p = _new(a, send=action != 'send', scheduled_at='2099-01-01T01:00:00Z')
        root = f"{S}/posts/{p['id']}"
        path, body = f'{root}/{action}', dict(version=1)
        if action in ('unapprove', 'release'):
            if action == 'release':
                assert _settings(a, after_approve='final_click').status_code == 200
            assert _approve(a, p).status_code == 200
        if action == 'restore':
            assert a.owner('POST', root + '/withdraw', json={}).status_code == 200
        if action == 'reject':
            body['reason'] = 'Different subject'
        if action in ('request-changes', 'image-request'):
            body['notes'] = 'Adjust the copy'
        if action in ('edit', 'edit+approve'):
            path = root + '/edit'
            body.update(caption='Changed', approve=action == 'edit+approve')
        if action == 'media':
            body['url'] = '/uploads/replace.png'
        if action == 'schedule':
            body.update(scheduled_at='2099-01-02T01:00:00Z', note='Reschedule')
        if action == 'clear':
            path, body = root + '/schedule', dict(clear=True)
        if action == 'comment':
            body['text'], ok = 'Thanks', 201
        if action in ('reuse', 'remix'):
            path, body['mode'], ok = root + '/reuse', action, 201
    before = _snapshot(a)
    failure = _lose_event(monkeypatch, event)
    refused = submit(method, path, json=body)
    assert failure == [event], refused.get_json()
    assert refused.status_code == 503 and refused.get_json()['code'] == 'write_interrupted'
    assert _snapshot(a) == before
    retry = submit(method, path, json=body)
    assert retry.status_code == ok, retry.get_json()
    assert _snapshot(a) != before
    if action == 'edit+approve':
        assert _get(a, p['id'])['verdict']['verdict'] == 'OWNER-APPROVED'
    if action in ('create', 'create+send', 'reuse', 'remix'):
        assert retry.get_json()['current_version'] == 1
        assert retry.get_json()['content']['content_hash']


def test_failed_first_version_leaves_no_incomplete_post(world, monkeypatch):
    a = world['a']
    before = _snapshot(a)
    create = BizStore.create

    def interrupted(self, collection, *args, **kw):
        if collection == social.VERSION:
            raise SchemaError(503, 'version_interrupted', 'Synthetic interruption')
        return create(self, collection, *args, **kw)

    monkeypatch.setattr(BizStore, 'create', interrupted)
    response = a.team('POST', f'{S}/posts', json={'title': 'New'})
    assert response.status_code == 503 and response.get_json()['code'] == 'version_interrupted'
    assert _snapshot(a) == before
    assert not a.owner('GET', f'{S}/posts').get_json()['posts']


def test_invalid_resolution_does_not_create_a_version_or_close_any_requests(world):
    a = world['a']
    p, other = _new(a), _new(a)
    root = f"{S}/posts/{p['id']}"
    ids = [a.owner('POST', f"{S}/posts/{item['id']}/request-changes",
                   json=dict(notes='Revise this', version=1)).get_json()['request_id'] for item in (p, other)]
    before = _snapshot(a)
    response = a.team('POST', root + '/edit', json=dict(version=1, caption='New', resolves=ids))
    assert response.status_code == 404
    assert _snapshot(a) == before
    retry = a.team('POST', root + '/edit', json=dict(version=1, caption='New', resolves=ids[:1]))
    assert retry.status_code == 200 and retry.get_json()['current_version'] == 2
    assert _get(a, p['id'])['requests'][0]['state'] == 'done'
    assert _get(a, other['id'])['requests'][0]['state'] == 'open'


def test_denied_inline_approval_leaves_the_owners_previous_post_intact(world):
    a = world['a']
    p = _new(a, who='owner')
    before = _snapshot(a)
    response = a.owner('POST', f"{S}/posts/{p['id']}/edit", json=dict(version=1, caption='New', approve=True))
    assert response.status_code == 403 and response.get_json()['code'] == 'approver_is_creator'
    assert _snapshot(a) == before


def test_bulk_approval_is_atomic_per_item(world, monkeypatch):
    a = world['a']
    posts = [_new(a) for _ in range(3)]
    failed = _lose_event(monkeypatch, 'soc_approved', posts[1]['id'])
    response = a.owner('POST', f'{S}/posts/approve-bulk',
                       json={'items': [dict(id=p['id'], version=1) for p in posts]})
    assert response.status_code == 200 and failed == ['soc_approved']
    assert [row['ok'] for row in response.get_json()['results']] == [True, False, True]
    assert [row['state'] for row in [_get(a, p['id']) for p in posts]] == [
        'approved', 'awaiting_approval', 'approved']
    assert _approve(a, posts[1]).status_code == 200


def _break_link(a, post, broken, other=None):
    with contextlib.closing(sqlite3.connect(a.db_dir / 'business.db')) as db:
        def read(rid):
            return json.loads(db.execute('SELECT data FROM records WHERE id = ?', (rid,)).fetchone()[0])

        rid = post['id']
        data = read(rid)
        if broken == 'missing':
            data.pop('current_version_id')
        elif broken == 'wrong_post':
            data['current_version_id'] = read(other['id'])['current_version_id']
        elif broken == 'bool_on_version':
            rid = data['current_version_id']
            data = read(rid)
            data['n'] = True
        else:
            data['current_version'] = {'wrong_number': 2, 'bool_on_post': True, 'float': 1.0}[broken]
        db.execute('UPDATE records SET data = ? WHERE id = ?', (json.dumps(data), rid))
        db.commit()


@pytest.mark.parametrize('broken', ['wrong_post', 'wrong_number', 'bool_on_version', 'bool_on_post', 'float'])
def test_broken_version_ownership_and_noninteger_numbers_are_read_only(world, broken):
    a = world['a']
    p = _new(a)
    other = _new(a, caption='Unrelated')
    _break_link(a, p, broken, other)
    before = _snapshot(a)
    root = f"{S}/posts/{p['id']}"
    cards = {c['id']: c for c in a.owner('GET', f'{S}/posts').get_json()['posts']}
    assert cards[p['id']].get('read_only') and not cards[p['id']]['content']['caption']
    assert cards[other['id']]['content']['caption'] == 'Unrelated'
    detail = a.owner('GET', root)
    assert detail.status_code == 500 and detail.get_json()['code'] == 'version_missing'
    assert 'Unrelated' not in detail.get_data(as_text=True)
    refused = _approve(a, p, version=2 if broken == 'wrong_number' else 1)
    assert refused.status_code >= 400
    assert _snapshot(a) == before


@pytest.mark.parametrize('action', ['send', 'schedule', 'withdraw', 'restore', 'reject', 'request-changes',
                                    'image-request', 'comment', 'unapprove'])
def test_missing_version_blocks_even_the_first_write(world, monkeypatch, action):
    a = world['a']
    p = _new(a, send=action != 'send')
    root = f"{S}/posts/{p['id']}"
    if action == 'restore':
        assert a.owner('POST', root + '/withdraw', json={}).status_code == 200
    if action == 'unapprove':
        assert _approve(a, p).status_code == 200
    _break_link(a, p, 'missing')
    before = _snapshot(a)
    attempted = []

    def track(method):
        def wrapped(self, collection, *args, **kwargs):
            if collection.startswith('soc_'):
                attempted.append(collection)
            return method(self, collection, *args, **kwargs)
        return wrapped

    for name in ('create', 'update', 'note_activity'):
        monkeypatch.setattr(BizStore, name, track(getattr(BizStore, name)))
    body = dict(version=1, scheduled_at='2099-01-02T01:00:00Z', reason='Reject', notes='Revise', text='Comment')
    result = a.owner('POST', f'{root}/{action}', json=body)
    assert result.status_code == 500 and result.get_json()['code'] == 'version_missing', result.get_json()
    assert not attempted
    assert _snapshot(a) == before


@pytest.mark.parametrize('version', [True, 1.0])
def test_approval_requires_an_integer_version_in_the_request(world, version):
    a = world['a']
    post = _new(a)
    before = _snapshot(a)
    refused = _approve(a, post, version=version)
    assert refused.status_code == 409 and refused.get_json()['code'] == 'stale_version'
    assert _snapshot(a) == before


def test_second_worker_rechecks_the_version_after_the_first_edit(world, monkeypatch, tmp_path, platform, clerk):
    a = world['a']
    p = _new(a)
    root = f"{S}/posts/{p['id']}"
    other = SocContainer(a.tenant, tmp_path / 'clients', platform, clerk)
    try:
        assert _get(other, p['id'])['current_version'] == 1
        before = _snapshot(a)
        competing = threading.Event()
        tx = BizStore._tx
        create = BizStore.create
        observed = []

        def mark_writer(self):
            if threading.current_thread() is worker:
                competing.set()
            return tx(self)

        def compete():
            observed.append(other.client.post(root + '/edit', headers={'X-Agent-Key': KEY[other.tenant]},
                                              json=dict(version=1, source=SRC, caption='Second edit')))

        worker = threading.Thread(target=compete, daemon=True)

        def overlap(self, collection, data, **kw):
            result = create(self, collection, data, **kw)
            if collection == social.VERSION and threading.current_thread() is not worker:
                # A separate reader sees no orphan version. The second writer is about to take the lock.
                assert _snapshot(a) == before
                worker.start()
                assert competing.wait(10)
            return result

        monkeypatch.setattr(BizStore, '_tx', mark_writer)
        monkeypatch.setattr(BizStore, 'create', overlap)
        with a.inside():
            first = a.team('POST', root + '/edit', json=dict(version=1, caption='First edit'))
            worker.join(30)
        assert not worker.is_alive()
        assert first.status_code == 200 and first.get_json()['current_version'] == 2
        assert observed[0].status_code == 409 and observed[0].get_json()['code'] == 'stale_version'
        assert _get(a, p['id'])['content']['caption'] == 'First edit'
        assert len(a.owner('GET', root + '/versions').get_json()['versions']) == 2
    finally:
        other.close()


def test_reentrant_write_fails_without_interfering_with_the_enclosing_request(world, monkeypatch):
    a = world['a']
    p = _new(a)
    root = f"{S}/posts/{p['id']}"
    observed = []
    note = BizStore.note_activity

    def interrupt(self, **kw):
        if kw['type_'] == 'soc_approved':
            observed.append(a.team('POST', root + '/withdraw', json={}))
        return note(self, **kw)

    monkeypatch.setattr(BizStore, 'note_activity', interrupt)
    assert _approve(a, p).status_code == 200
    assert observed[0].status_code == 503 and observed[0].get_json()['code'] == 'write_in_progress'
    assert _get(a, p['id'])['verdict']['verdict'] == 'OWNER-APPROVED'


def test_writer_never_needs_a_second_connection_for_media_settings_or_verdict(world, monkeypatch):
    a = world['a']
    photo = a.agent('POST', f'{B}/files', data={'file': (io.BytesIO(PNG), 'image.png'), 'source': json.dumps(SRC)},
                    content_type='multipart/form-data')
    assert photo.status_code in (200, 201)
    ref = 'biz-file:' + photo.get_json()['id']
    read = BizStore._read

    def guarded(self):
        assert self.path not in getattr(_TX_HELD, 'paths', set()), 'second connection while holding the writer'
        return read(self)

    monkeypatch.setattr(BizStore, '_read', guarded)
    change = _settings(a, publisher_mode='dry_run', after_approve='final_click')
    assert change.status_code == 200 and change.get_json()['after_approve'] == 'final_click'
    p = _new(a, media=[{'file': ref}])
    root = f"{S}/posts/{p['id']}"
    assert _approve(a, p).status_code == 200
    _age_approvals(a, p['id'])
    dry_run = dict(source=SRC, mode='dry_run', content_hash=p['content']['content_hash'])
    refused = a.agent('POST', root + '/postiz', json=dry_run)
    assert refused.status_code == 409 and refused.get_json()['code'] == 'waiting_final_click'
    assert a.team('POST', root + '/release', json={}).status_code == 200
    dry = a.agent('POST', root + '/postiz', json=dry_run)
    assert dry.status_code == 200 and dry.get_json()['recorded'] == 'dry_run'
    assert _get(a, p['id'])['state'] == 'approved'

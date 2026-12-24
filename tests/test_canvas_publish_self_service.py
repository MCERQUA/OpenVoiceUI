"""Canvas publish is self-service for the tenant agent (#477).

Two measured cases drove this:

* 2026-09-04 — a finished client deliverable could not be published by the
  agent; the refusal said "auth" when the real cause was an admin lock, and a
  duplicate '<id>.html' manifest key rendered a phantom tile with a 404 link.
* 2026-10-14 — a page registered with NO ``is_locked`` key was treated as
  locked (fail closed), so the agent's PATCH was refused; and the first PATCH
  after writing a file straight to canvas-pages/ returned "Page not found"
  until a throttled manifest GET happened to run discovery.

Every test here runs against a throwaway manifest + pages dir, not the
tenant's. Admin identity is patched at ``services.auth.is_admin_user``.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

AGENT_KEY = 'test-agent-key-477'
OLD = (datetime.now() - timedelta(hours=1)).isoformat()


@pytest.fixture
def canvas_env(tmp_path, monkeypatch):
    """Point routes.canvas at a scratch manifest + pages dir and reset its caches."""
    from routes import canvas
    pages_dir = tmp_path / 'canvas-pages'
    pages_dir.mkdir()
    manifest_path = tmp_path / 'canvas-manifest.json'
    monkeypatch.setattr(canvas, 'CANVAS_PAGES_DIR', pages_dir)
    monkeypatch.setattr(canvas, 'CANVAS_MANIFEST_PATH', manifest_path)
    monkeypatch.setattr(canvas, '_manifest_cache', {'data': None, 'mtime': 0})
    monkeypatch.setattr(canvas, '_last_sync_time', 0)
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    return canvas, pages_dir, manifest_path


@pytest.fixture(scope='module')
def app_client():
    """App with the auth gate ENFORCED (Clerk key set) and a known agent key.

    Hosted tenants always run this way; a test app with auth disabled would
    pass the agent requests through without ever exercising the X-Agent-Key
    carve-out that the real agent depends on. Both env vars are read by
    create_app() at construction time, so they are set here, not per test.
    """
    import os
    saved = {k: os.environ.get(k) for k in ('CLERK_PUBLISHABLE_KEY', 'AGENT_API_KEY')}
    os.environ['CLERK_PUBLISHABLE_KEY'] = 'pk_test_477'
    os.environ['AGENT_API_KEY'] = AGENT_KEY
    try:
        from app import create_app
        app, _ = create_app(config_override={'TESTING': True})
        from routes.canvas import canvas_bp   # server.py registers it, create_app() does not
        app.register_blueprint(canvas_bp)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return app.test_client()


def _as_admin():
    """Present a valid Clerk session whose user is an admin (all three seams)."""
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(patch('services.auth.get_token_from_request', return_value='tok'))
    stack.enter_context(patch('services.auth.verify_clerk_token', return_value='user_admin_477'))
    stack.enter_context(patch('services.auth.is_admin_user', return_value=True))
    return stack


def _write_manifest(manifest_path, pages):
    manifest_path.write_text(json.dumps({
        'version': 1, 'categories': {}, 'pages': pages,
        'uncategorized': [], 'recently_viewed': [], 'user_custom_order': None,
    }))


def _entry(**overrides):
    base = {'filename': 'deliverable.html', 'display_name': 'Deliverable',
            'category': 'uncategorized', 'created': OLD, 'is_public': False}
    base.update(overrides)
    return base


def _agent_patch(client, page_id, body):
    return client.patch(f'/api/canvas/manifest/page/{page_id}', json=body,
                        headers={'X-Agent-Key': AGENT_KEY})


# ---------------------------------------------------------------------------
# Creation paths write is_locked explicitly
# ---------------------------------------------------------------------------

class TestExplicitLockOnCreation:
    def test_discovered_file_gets_is_locked_false(self, canvas_env):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'hr-blog-search-tuneup.html').write_text('<h1>tuneup</h1>')
        manifest = canvas.sync_canvas_manifest()
        entry = manifest['pages']['hr-blog-search-tuneup']
        assert entry['is_locked'] is False
        assert entry['is_public'] is False
        on_disk = json.loads(manifest_path.read_text())['pages']['hr-blog-search-tuneup']
        assert 'is_locked' in on_disk and on_disk['is_locked'] is False

    def test_discovery_preserves_an_existing_explicit_lock(self, canvas_env):
        # A legacy entry keyed with 'file' instead of 'filename' is re-synced;
        # an admin lock it already carries must survive the normalisation.
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'legacy.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'legacy': {'file': 'legacy.html', 'is_locked': True}})
        manifest = canvas.sync_canvas_manifest()
        assert manifest['pages']['legacy']['is_locked'] is True

    def test_agent_created_page_gets_is_locked_false(self, canvas_env):
        canvas, pages_dir, _ = canvas_env
        (pages_dir / 'songs.html').write_text('<p>songs</p>')
        entry = canvas.add_page_to_manifest('songs.html', 'Songs', content='<p>songs</p>')
        assert entry['is_locked'] is False
        assert entry['is_public'] is False


# ---------------------------------------------------------------------------
# PATCH is_public — unlocked is self-service, locked names the lock
# ---------------------------------------------------------------------------

class TestAgentPublish:
    def test_agent_can_publish_an_unlocked_page(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False)})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': True})
        assert resp.status_code == 200, resp.get_json()
        assert resp.get_json()['page']['is_public'] is True
        assert json.loads(manifest_path.read_text())['pages']['deliverable']['is_public'] is True

    def test_agent_publish_on_locked_page_is_403_naming_the_lock(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=True)})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': True})
        assert resp.status_code == 403
        body = resp.get_json()
        assert body['code'] == 'page_locked'
        assert body['is_locked'] is True
        assert body['lock_source'] == 'explicit'
        assert 'locked' in body['error'].lower()
        assert 'auth_required' not in json.dumps(body)
        # The page stayed private.
        assert json.loads(manifest_path.read_text())['pages']['deliverable']['is_public'] is False

    def test_agent_publish_on_entry_without_key_is_403_naming_absent_key(self, canvas_env, app_client):
        # Tonight's case: registered outside the app, no is_locked key at all.
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry()})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': True})
        assert resp.status_code == 403
        body = resp.get_json()
        assert body['code'] == 'page_lock_unset'
        assert body['is_locked'] is None
        assert body['lock_source'] == 'absent_key'
        assert 'how_to_unlock' in body

    def test_agent_can_always_make_a_locked_page_private(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=True, is_public=True)})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': False})
        assert resp.status_code == 200
        assert json.loads(manifest_path.read_text())['pages']['deliverable']['is_public'] is False

    def test_agent_cannot_change_the_lock(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=True)})
        resp = _agent_patch(app_client, 'deliverable', {'is_locked': False})
        assert resp.status_code == 403
        assert resp.get_json()['code'] == 'admin_only'

    def test_admin_can_publish_a_locked_page(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=True)})
        with _as_admin():
            resp = app_client.patch('/api/canvas/manifest/page/deliverable', json={'is_public': True})
        assert resp.status_code == 200
        assert json.loads(manifest_path.read_text())['pages']['deliverable']['is_public'] is True


# ---------------------------------------------------------------------------
# Discovery happens before the request is judged
# ---------------------------------------------------------------------------

class TestDiscoveryBeforePatch:
    def test_first_patch_after_writing_a_file_is_not_page_not_found(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'fresh.html').write_text('<h1>fresh</h1>')
        assert not manifest_path.exists()  # nothing has registered it yet
        resp = _agent_patch(app_client, 'fresh', {'description': 'just written'})
        assert resp.status_code == 200, resp.get_json()
        entry = json.loads(manifest_path.read_text())['pages']['fresh']
        assert entry['description'] == 'just written'
        assert entry['is_locked'] is False

    def test_first_publish_after_writing_a_file_hits_cooldown_not_404(self, canvas_env, app_client):
        # A just-discovered file has created == now, so the 30 s cooldown is the
        # honest answer — and it must say so, not "Page not found".
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'fresh.html').write_text('<h1>fresh</h1>')
        resp = _agent_patch(app_client, 'fresh', {'is_public': True})
        assert resp.status_code == 429
        body = resp.get_json()
        assert body['code'] == 'publish_cooldown'
        assert 0 < body['retry_after_seconds'] <= 30

    def test_get_metadata_discovers_a_new_file_too(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'fresh.html').write_text('<h1>fresh</h1>')
        resp = app_client.get('/api/canvas/manifest/page/fresh')
        assert resp.status_code == 200
        assert resp.get_json()['filename'] == 'fresh.html'

    def test_missing_file_is_404_that_names_the_cause(self, canvas_env, app_client):
        resp = _agent_patch(app_client, 'never-written', {'is_public': True})
        assert resp.status_code == 404
        body = resp.get_json()
        assert body['code'] == 'page_not_found'
        assert body['file_on_disk'] is False

    def test_html_suffixed_id_is_an_alias(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False)})
        resp = _agent_patch(app_client, 'deliverable.html', {'is_public': True})
        assert resp.status_code == 200
        pages = json.loads(manifest_path.read_text())['pages']
        assert pages['deliverable']['is_public'] is True
        assert 'deliverable.html' not in pages


# ---------------------------------------------------------------------------
# Duplicate '<id>.html' keys are folded into '<id>'
# ---------------------------------------------------------------------------

class TestDuplicateKeyNormalisation:
    def test_sync_merges_html_keyed_duplicate_into_stem(self, canvas_env):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'client-songs.html').write_text('<p>songs</p>')
        manifest_path.write_text(json.dumps({
            'version': 1,
            'categories': {'music': {'name': 'Music', 'icon': '', 'color': '',
                                     'pages': ['client-songs', 'client-songs.html']}},
            'pages': {
                'client-songs': _entry(filename='client-songs.html', category='music', is_locked=False),
                'client-songs.html': {'filename': 'client-songs.html', 'category': 'music',
                                      'created': OLD, 'description': 'from the dup'},
            },
            'uncategorized': [], 'recently_viewed': ['client-songs.html'], 'user_custom_order': None,
        }))
        manifest = canvas.sync_canvas_manifest()
        assert 'client-songs.html' not in manifest['pages']
        merged = manifest['pages']['client-songs']
        assert merged['is_locked'] is False            # stem entry's field wins
        assert merged['description'] == 'from the dup'  # dup fills what stem lacked
        assert manifest['categories']['music']['pages'] == ['client-songs']
        assert manifest['recently_viewed'] == ['client-songs']

    def test_sync_renames_lone_html_key(self, canvas_env):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'lone.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'lone.html': _entry(filename='lone.html', is_locked=False)})
        manifest = canvas.sync_canvas_manifest()
        assert set(manifest['pages']) == {'lone'}
        assert manifest['pages']['lone']['is_locked'] is False


# ---------------------------------------------------------------------------
# PR #540 review findings — each was a way to publish a page that must stay private
# ---------------------------------------------------------------------------

def _unauth_pages_get(canvas, app_client, monkeypatch, filename):
    """What the /pages/ gate serves to an anonymous reader right now."""
    monkeypatch.setattr(canvas, 'CANVAS_REQUIRE_AUTH', True)
    monkeypatch.setattr(canvas, '_manifest_cache', {'data': None, 'mtime': 0})
    with patch('services.auth.get_token_from_request', return_value=None):
        return app_client.get(f'/pages/{filename}')


class TestNonBooleanFlagsAreRejected:
    # Pre-existing on main: guards tested `is True`, the field loop stored any
    # value, and the /pages/ gate reads it truthy — so each of these published a
    # LOCKED page inside the cooldown with the agent key.
    @pytest.mark.parametrize('val', [1, 'true', 'no', [1]])
    def test_non_bool_is_public_is_400_and_nothing_is_stored(self, canvas_env, app_client, monkeypatch, val):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>secret</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=True, created=datetime.now().isoformat())})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': val})
        assert resp.status_code == 400
        assert resp.get_json()['code'] == 'invalid_type'
        assert json.loads(manifest_path.read_text())['pages']['deliverable']['is_public'] is False
        assert _unauth_pages_get(canvas, app_client, monkeypatch, 'deliverable.html').status_code != 200

    def test_non_bool_is_locked_is_400_even_for_admin(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=True)})
        with _as_admin():
            resp = app_client.patch('/api/canvas/manifest/page/deliverable', json={'is_locked': 'false'})
        assert resp.status_code == 400
        assert json.loads(manifest_path.read_text())['pages']['deliverable']['is_locked'] is True

    def test_non_object_body_is_400(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False)})
        resp = _agent_patch(app_client, 'deliverable', [{'is_public': True}])
        assert resp.status_code == 400


class TestAliasResolvesToTheGatedEntry:
    def test_alias_hits_stem_not_phantom_when_both_exist(self, canvas_env, app_client, monkeypatch):
        # Pre-normalisation manifest: 'foo' (locked, the entry the gate reads)
        # and a phantom 'foo.html' (unlocked). The alias must answer for 'foo'.
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'foo.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'foo': _entry(filename='foo.html', is_locked=True),
                                        'foo.html': _entry(filename='foo.html', is_locked=False)})
        resp = _agent_patch(app_client, 'foo.html', {'is_public': True})
        assert resp.status_code == 403
        assert resp.get_json()['code'] == 'page_locked'
        pages = json.loads(manifest_path.read_text())['pages']
        assert pages['foo']['is_public'] is False
        assert pages.get('foo.html', {}).get('is_public') is not True
        assert _unauth_pages_get(canvas, app_client, monkeypatch, 'foo.html').status_code != 200


class TestMergeKeepsTheMoreRestrictiveFlags:
    def test_lock_held_on_the_duplicate_survives_merge(self, canvas_env):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'foo.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'foo': _entry(filename='foo.html', is_locked=False),
                                        'foo.html': _entry(filename='foo.html', is_locked=True)})
        manifest = canvas.sync_canvas_manifest()
        assert manifest['pages']['foo']['is_locked'] is True

    def test_public_flag_on_the_duplicate_does_not_publish_the_stem(self, canvas_env):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'foo.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'foo': _entry(filename='foo.html', is_locked=True, is_public=False),
                                        'foo.html': _entry(filename='foo.html', is_locked=False, is_public=True)})
        manifest = canvas.sync_canvas_manifest()
        assert manifest['pages']['foo']['is_public'] is False
        assert manifest['pages']['foo']['is_locked'] is True


class TestSyncNeverFlipsAnExistingEntry:
    def test_legacy_file_keyed_entry_keeps_its_absent_lock_across_an_unauth_manifest_get(self, canvas_env, app_client):
        # The sync runs on an UNAUTHENTICATED manifest GET. A pre-existing entry
        # with no is_locked key must come out of it still key-absent (locked),
        # not rewritten to is_locked:false — reviewer-measured 403 -> GET -> 200.
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'legacy.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'legacy': {'file': 'legacy.html', 'title': 'Legacy',
                                                   'created': OLD, 'is_public': False}})
        before = _agent_patch(app_client, 'legacy', {'is_public': True})
        assert before.status_code == 403 and before.get_json()['code'] == 'page_lock_unset'
        assert app_client.get('/api/canvas/manifest').status_code == 200   # anonymous, public-read prefix
        after = _agent_patch(app_client, 'legacy', {'is_public': True})
        assert after.status_code == 403 and after.get_json()['code'] == 'page_lock_unset'
        entry = json.loads(manifest_path.read_text())['pages']['legacy']
        assert 'is_locked' not in entry
        assert entry['filename'] == 'legacy.html'   # it WAS normalised, just not unlocked


# ---------------------------------------------------------------------------
# 401 names what it accepts — never confusable with a lock
# ---------------------------------------------------------------------------

class TestAuthRequiredNamesAcceptedCredentials:
    def test_401_lists_accepted_credentials(self, app_client):
        resp = app_client.patch('/api/canvas/manifest/page/anything', json={'is_public': True},
                                headers={'X-Gateway-Token': 'not-a-credential-this-gate-reads'})
        assert resp.status_code == 401
        body = resp.get_json()
        assert body['code'] == 'auth_required'
        assert any('X-Agent-Key' in c for c in body['accepted_credentials'])
        assert 'locked' not in json.dumps(body).lower()


# ---------------------------------------------------------------------------
# 30 s cooldown reads tz-aware 'created' values (meshy/custom-faces write UTC
# offsets; ~12% of live manifest entries). A naive-minus-aware subtraction used
# to raise TypeError, which the fail-closed branch turned into a 409 on a
# perfectly valid publish.
# ---------------------------------------------------------------------------

class TestCooldownCreatedFormats:
    @pytest.mark.parametrize('created', ['2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00Z',
                                         '2026-01-01T05:30:00+05:30'])
    def test_old_tz_aware_created_publishes(self, canvas_env, app_client, created):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False, created=created)})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': True})
        assert resp.status_code == 200, resp.get_json()

    def test_fresh_tz_aware_created_still_hits_cooldown(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        fresh = datetime.now(timezone.utc).isoformat()
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False, created=fresh)})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': True})
        assert resp.status_code == 429
        assert resp.get_json()['code'] == 'publish_cooldown'

    def test_unparseable_created_still_fails_closed(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>done</p>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False, created='not-a-date')})
        resp = _agent_patch(app_client, 'deliverable', {'is_public': True})
        assert resp.status_code == 409
        assert resp.get_json()['code'] == 'created_unverifiable'


# ---------------------------------------------------------------------------
# PATCH never answers "ok" while dropping a field
# ---------------------------------------------------------------------------

class TestPatchFields:
    @pytest.fixture
    def page(self, canvas_env):
        _, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<h1>d</h1>')
        _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False)})
        return manifest_path

    @staticmethod
    def _stored(manifest_path):
        return json.loads(manifest_path.read_text())['pages']['deliverable']

    @pytest.mark.parametrize('value', [False, True])
    def test_deliver_to_owner_saved_and_returned_by_get(self, app_client, page, value):
        if value:      # releasing a held page is the admin path
            with _as_admin():
                resp = _agent_patch(app_client, 'deliverable', {'deliver_to_owner': value})
        else:
            resp = _agent_patch(app_client, 'deliverable', {'deliver_to_owner': value})
        assert resp.status_code == 200
        assert resp.get_json()['page']['deliver_to_owner'] is value
        assert self._stored(page)['deliver_to_owner'] is value
        got = app_client.get('/api/canvas/manifest/page/deliverable',
                             headers={'X-Agent-Key': AGENT_KEY})
        assert got.get_json()['deliver_to_owner'] is value

    def test_deliver_to_owner_survives_a_sync(self, app_client, canvas_env, page):
        canvas, pages_dir, _ = canvas_env
        _agent_patch(app_client, 'deliverable', {'deliver_to_owner': False})
        (pages_dir / 'another.html').write_text('<h1>a</h1>')
        assert canvas.sync_canvas_manifest()['pages']['deliverable']['deliver_to_owner'] is False

    @pytest.mark.parametrize('value', ['false', 'true', 0, 1, None, []])
    def test_deliver_to_owner_must_be_a_boolean(self, app_client, page, value):
        resp = _agent_patch(app_client, 'deliverable', {'deliver_to_owner': value})
        assert resp.status_code == 400
        assert resp.get_json()['code'] == 'invalid_type'
        assert resp.get_json()['field'] == 'deliver_to_owner'
        assert 'deliver_to_owner' not in self._stored(page)

    def test_unknown_field_is_refused_and_named(self, app_client, page):
        resp = _agent_patch(app_client, 'deliverable', {'deliver_to_ownr': False})
        assert resp.status_code == 400
        body = resp.get_json()
        assert body['code'] == 'unknown_field'
        assert body['fields'] == ['deliver_to_ownr']
        assert 'deliver_to_ownr' in body['error']
        assert 'deliver_to_ownr' not in self._stored(page)

    def test_known_and_unknown_mixed_saves_nothing(self, app_client, page):
        before = page.read_text()
        resp = _agent_patch(app_client, 'deliverable', {
            'display_name': 'Changed', 'deliver_to_owner': False, 'colour': 'red'})
        assert resp.status_code == 400
        assert resp.get_json()['fields'] == ['colour']
        assert page.read_text() == before

    @pytest.mark.parametrize('raw,content_type', [
        ('{"deliver_to_owner": false}', 'application/x-www-form-urlencoded'),
        ('{"deliver_to_owner": false', 'application/json'),
        ('[]', 'application/json'),
    ])
    def test_unreadable_body_is_refused(self, app_client, page, raw, content_type):
        before = page.read_text()
        resp = app_client.patch('/api/canvas/manifest/page/deliverable', data=raw,
                                content_type=content_type,
                                headers={'X-Agent-Key': AGENT_KEY})
        assert resp.status_code == 400
        assert resp.get_json()['code'] == 'bad_request'
        assert page.read_text() == before

    def test_empty_body_still_ok(self, app_client, page):
        resp = app_client.patch('/api/canvas/manifest/page/deliverable',
                                headers={'X-Agent-Key': AGENT_KEY})
        assert resp.status_code == 200

    @pytest.mark.parametrize('field,value', [
        ('display_name', 'N'), ('description', 'D'), ('category', 'work'), ('tags', ['a']),
        ('starred', True), ('icon', 'i'), ('style', 's'),
    ])
    def test_existing_fields_still_saved(self, app_client, page, field, value):
        resp = _agent_patch(app_client, 'deliverable', {field: value})
        assert resp.status_code == 200
        assert self._stored(page)[field] == value

    def test_no_credential_is_still_401(self, app_client, page):
        resp = app_client.patch('/api/canvas/manifest/page/deliverable',
                                json={'deliver_to_owner': False})
        assert resp.status_code == 401
        assert 'deliver_to_owner' not in self._stored(page)


# ---------------------------------------------------------------------------
# Making a page private is never refused
# ---------------------------------------------------------------------------

def _pages(manifest_path):
    return json.loads(manifest_path.read_text())['pages']


@pytest.fixture
def public_page(canvas_env):
    _, pages_dir, manifest_path = canvas_env
    (pages_dir / 'deliverable.html').write_text('<h1>d</h1>')
    _write_manifest(manifest_path, {'deliverable': _entry(is_locked=False, is_public=True)})
    return manifest_path


class TestPrivateIsAlwaysApplied:
    @pytest.mark.parametrize('extra,status,code', [
        ({'colour': 'red'}, 400, 'unknown_field'),
        ({'display_name': None}, 400, 'invalid_type'),
        ({'deliver_to_owner': 'no'}, 400, 'invalid_type'),
        ({'voice_aliases': 'd'}, 400, 'invalid_type'),
        ({'is_locked': True}, 403, 'admin_only'),
        ({'deliver_to_owner': True}, 403, 'admin_only'),
    ])
    def test_a_refused_request_still_makes_the_page_private(self, app_client, public_page, extra, status, code):
        resp = _agent_patch(app_client, 'deliverable', {**extra, 'is_public': False})
        assert resp.status_code == status, resp.get_json()
        body = resp.get_json()
        assert body['code'] == code
        assert body['applied'] == ['is_public']
        assert 'private' in body['error'] and 'Nothing was saved' not in body['error']
        entry = _pages(public_page)['deliverable']
        assert entry['is_public'] is False
        assert entry['display_name'] == 'Deliverable' and 'colour' not in entry    # nothing else

    def test_body_without_a_json_content_type_still_makes_the_page_private(self, app_client, public_page):
        resp = app_client.patch('/api/canvas/manifest/page/deliverable', data='{"is_public": false}',
                                content_type='application/x-www-form-urlencoded',
                                headers={'X-Agent-Key': AGENT_KEY})
        assert resp.status_code == 400
        assert resp.get_json()['applied'] == ['is_public']
        assert _pages(public_page)['deliverable']['is_public'] is False

    def test_page_listed_only_under_its_file_name(self, canvas_env, app_client):
        _, pages_dir, manifest_path = canvas_env
        (pages_dir / 'foo.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {'foo.html': _entry(filename='foo.html', is_locked=False, is_public=True)})
        resp = _agent_patch(app_client, 'foo', {'is_public': False, 'colour': 'red'})
        assert resp.status_code == 400
        assert [e['is_public'] for e in _pages(manifest_path).values()] == [False]

    def test_refusal_without_it_says_nothing_was_saved(self, app_client, public_page):
        resp = _agent_patch(app_client, 'deliverable', {'colour': 'red'})
        assert 'Nothing was saved' in resp.get_json()['error']
        assert 'applied' not in resp.get_json()
        assert _pages(public_page)['deliverable']['is_public'] is True


class TestKnownNamesAreSkippedNotRefused:
    def test_names_the_route_does_not_save_are_listed_in_ignored(self, app_client, public_page):
        resp = _agent_patch(app_client, 'deliverable', {
            'display_name': 'New', 'filename': 'other.html', 'title': 'T', 'created': 'x', 'is_public': False})
        assert resp.status_code == 200, resp.get_json()
        assert resp.get_json()['ignored'] == ['created', 'filename', 'title']
        entry = _pages(public_page)['deliverable']
        assert entry['display_name'] == 'New' and entry['is_public'] is False
        assert entry['filename'] == 'deliverable.html' and entry['created'] == OLD and 'title' not in entry

    def test_no_ignored_key_when_nothing_was_skipped(self, app_client, public_page):
        assert 'ignored' not in _agent_patch(app_client, 'deliverable', {'starred': True}).get_json()

    def test_a_record_read_with_get_can_be_sent_back(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'deliverable.html').write_text('<p>x</p>')
        canvas.sync_canvas_manifest()
        _agent_patch(app_client, 'deliverable', {'deliver_to_owner': False})
        record = app_client.get('/api/canvas/manifest/page/deliverable',
                                headers={'X-Agent-Key': AGENT_KEY}).get_json()
        record.pop('is_locked')     # admin only, sent by nobody else
        resp = _agent_patch(app_client, 'deliverable', record)
        assert resp.status_code == 200, resp.get_json()

    def test_voice_aliases_are_saved(self, app_client, public_page):
        resp = _agent_patch(app_client, 'deliverable', {
            'category': 'work', 'display_name': 'New', 'is_public': False, 'voice_aliases': ['my page', 'plan']})
        assert resp.status_code == 200, resp.get_json()
        entry = _pages(public_page)['deliverable']
        assert entry['voice_aliases'] == ['my page', 'plan'] and entry['is_public'] is False

    @pytest.mark.parametrize('value', ['a', None, 1, {'a': 1}, ['a', 2], [None]])
    def test_voice_aliases_take_a_list_of_strings_only(self, app_client, public_page, value):
        resp = _agent_patch(app_client, 'deliverable', {'voice_aliases': value})
        assert resp.status_code == 400
        assert resp.get_json()['code'] == 'invalid_type'
        assert 'voice_aliases' not in _pages(public_page)['deliverable']


class TestTextFieldsTakeStrings:
    @pytest.mark.parametrize('field', ['display_name', 'description', 'category', 'icon', 'style'])
    @pytest.mark.parametrize('value', [None, 5])
    def test_not_a_string_is_400(self, app_client, public_page, field, value):
        before = public_page.read_text()
        resp = _agent_patch(app_client, 'deliverable', {field: value})
        assert resp.status_code == 400
        assert resp.get_json()['code'] == 'invalid_type' and resp.get_json()['field'] == field
        assert public_page.read_text() == before


class TestEchoedNamesAreCapped:
    def test_many_long_names(self, app_client, public_page):
        body = {f'{i:03d}' + 'x' * 5000: 1 for i in range(100)}
        resp = _agent_patch(app_client, 'deliverable', body)
        assert resp.status_code == 400
        got = resp.get_json()
        assert len(got['fields']) == 20 and max(map(len, got['fields'])) <= 67
        assert got['fields_total'] == 100 and 'and 80 more' in got['error']
        assert len(resp.get_data()) < 10_000


class TestRefusedRequestDoesNotRegisterAPage:
    @pytest.mark.parametrize('body,status', [
        ({'colour': 'red'}, 400),
        ({'starred': True, 'display_name': None}, 400),
        ([1], 400),
        ({'is_locked': True}, 403),
        ({'deliver_to_owner': True}, 403),
        ({'is_public': True}, 429),           # the file was written a moment ago
        ({'is_public': False, 'colour': 'red'}, 400),
    ])
    def test_manifest_is_untouched(self, canvas_env, app_client, body, status):
        _, pages_dir, manifest_path = canvas_env
        _write_manifest(manifest_path, {})
        (pages_dir / 'fresh.html').write_text('<p>x</p>')
        before = manifest_path.read_text()
        resp = _agent_patch(app_client, 'fresh', body)
        assert resp.status_code == status, resp.get_json()
        assert manifest_path.read_text() == before

    def test_accepted_request_still_registers_it(self, canvas_env, app_client):
        _, pages_dir, manifest_path = canvas_env
        _write_manifest(manifest_path, {})
        (pages_dir / 'fresh.html').write_text('<p>x</p>')
        assert _agent_patch(app_client, 'fresh', {'deliver_to_owner': False}).status_code == 200
        assert _pages(manifest_path)['fresh']['deliver_to_owner'] is False


# ---------------------------------------------------------------------------
# The owner-delivery hold: agent sets it, admin releases it, it is not lost
# ---------------------------------------------------------------------------

class TestDeliveryHold:
    @pytest.fixture
    def held(self, canvas_env, app_client):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'draft.html').write_text('<h1>the draft</h1>')
        canvas.sync_canvas_manifest()
        assert _agent_patch(app_client, 'draft', {'deliver_to_owner': False}).status_code == 200
        return canvas, pages_dir, manifest_path

    def test_agent_key_cannot_release(self, app_client, held):
        resp = _agent_patch(app_client, 'draft', {'deliver_to_owner': True})
        assert resp.status_code == 403
        assert resp.get_json()['code'] == 'admin_only'
        assert _pages(held[2])['draft']['deliver_to_owner'] is False

    def test_admin_can_release(self, app_client, held):
        with _as_admin():
            resp = _agent_patch(app_client, 'draft', {'deliver_to_owner': True})
        assert resp.status_code == 200
        assert _pages(held[2])['draft']['deliver_to_owner'] is True

    def test_kept_when_the_file_is_renamed(self, held):
        canvas, pages_dir, manifest_path = held
        (pages_dir / 'draft.html').rename(pages_dir / 'final.html')
        canvas.sync_canvas_manifest()
        pages = _pages(manifest_path)
        assert 'draft' not in pages and pages['final']['deliver_to_owner'] is False

    def test_kept_when_edited_then_renamed_after_a_sync(self, held):
        canvas, pages_dir, manifest_path = held
        (pages_dir / 'draft.html').write_text('<h1>second version</h1>')
        canvas.sync_canvas_manifest()
        (pages_dir / 'draft.html').rename(pages_dir / 'final.html')
        canvas.sync_canvas_manifest()
        assert _pages(manifest_path)['final']['deliver_to_owner'] is False

    def test_kept_when_the_first_request_names_the_new_file(self, app_client, held):
        _, pages_dir, manifest_path = held
        (pages_dir / 'draft.html').rename(pages_dir / 'final.html')
        assert _agent_patch(app_client, 'final', {'starred': True}).status_code == 200
        assert _pages(manifest_path)['final']['deliver_to_owner'] is False

    def test_a_different_new_page_is_not_held(self, held):
        canvas, pages_dir, manifest_path = held
        (pages_dir / 'draft.html').rename(pages_dir / 'draft.bak')
        (pages_dir / 'unrelated.html').write_text('<h1>something else</h1>')
        canvas.sync_canvas_manifest()
        assert 'deliver_to_owner' not in _pages(manifest_path)['unrelated']

    @pytest.mark.parametrize('stem,duplicate', [(True, False), (False, True)])
    def test_false_wins_when_duplicate_keys_merge(self, canvas_env, stem, duplicate):
        canvas, pages_dir, manifest_path = canvas_env
        (pages_dir / 'foo.html').write_text('<p>x</p>')
        _write_manifest(manifest_path, {
            'foo': _entry(filename='foo.html', deliver_to_owner=stem),
            'foo.html': _entry(filename='foo.html', deliver_to_owner=duplicate)})
        assert canvas.sync_canvas_manifest()['pages']['foo']['deliver_to_owner'] is False

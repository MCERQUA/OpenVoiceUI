"""Wave 1b tests (host 015): B1 social integrations + default-on social pack + made posts/images + B3 brand_kit DB read."""
import json
from pathlib import Path

import pytest

OWNER_A = 'user_owner_a'
OWNER_B = 'user_owner_b'
KEY_A = 'agent-key-wave1b-a'
KEY_B = 'agent-key-wave1b-b'
B = '/api/biz/v1'


def _make_app(tmp_path, monkeypatch, tenant, owner, key, *, uploads_dir=None, owner_map=None):
    db_dir = tmp_path / tenant / 'db'
    up_dir = uploads_dir or (tmp_path / tenant / 'uploads')
    up_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', key)
    monkeypatch.setenv('JAMBOT_TENANT', tenant)
    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))
    monkeypatch.setenv('ALLOWED_USER_IDS', owner)
    monkeypatch.setenv('BIZ_OWNER_CLERK_IDS', owner)
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    monkeypatch.delenv('POSTIZ_API_URL', raising=False)
    monkeypatch.delenv('POSTIZ_API_KEY', raising=False)
    if owner_map is not None:
        monkeypatch.setenv('POSTIZ_OWNER_MAP', str(owner_map))
    else:
        monkeypatch.delenv('POSTIZ_OWNER_MAP', raising=False)

    import routes.biz as rb
    import services.auth as auth
    from services.biz.store import BizStore

    monkeypatch.setattr(rb, '_open_main', lambda: BizStore(db_dir, tenant))
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok')
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda _t: owner)

    from app import create_app
    cfg = {
        'TESTING': True,
        'RATELIMIT_ENABLED': False,
        'BRAND_KIT_UPLOADS_DIR': str(up_dir),
        'SOCIAL_UPLOADS_DIR': str(up_dir),
        'BRAND_KIT_USAGE_LOG': str(tmp_path / tenant / '.api-usage.jsonl'),
    }
    if owner_map is not None:
        cfg['POSTIZ_OWNER_MAP'] = str(owner_map)
    app, _ = create_app(config_override=cfg)
    if rb.biz_bp.name not in app.blueprints:
        app.register_blueprint(rb.biz_bp)
    return app, app.test_client(), db_dir, up_dir


def _close_store(app):
    store = app.extensions.get('biz', {}).get('store')
    if store:
        store.close()


def test_social_pack_enabled_by_default_on_new_store(tmp_path, monkeypatch):
    app, client, _db, _up = _make_app(tmp_path, monkeypatch, 'tenant-a', OWNER_A, KEY_A)
    try:
        r = client.get(f'{B}/packs')
        assert r.status_code == 200
        assert 'social' in r.get_json()['enabled']
        # /soc/posts answers 200 immediately without manual pack enable
        rp = client.get(f'{B}/soc/posts')
        assert rp.status_code == 200
        assert rp.get_json()['posts'] == []
    finally:
        _close_store(app)


def test_soc_integrations_reads_owner_map_and_refuses_foreign_channel(tmp_path, monkeypatch):
    omap = tmp_path / 'owner-map.json'
    omap.write_text(json.dumps({
        'tenant-a': ['ch_a_facebook'],
        'tenant-b': ['ch_b_fb', 'ch_b_ig'],
    }), encoding='utf-8')

    app_a, client_a, _, _ = _make_app(tmp_path, monkeypatch, 'tenant-a', OWNER_A, KEY_A, owner_map=omap)
    try:
        r = client_a.get(f'{B}/soc/integrations')
        assert r.status_code == 200
        body = r.get_json()
        assert body['state'] == 'connected'
        assert body['status'] == 'connected'
        assert body['connected'] is True
        ids = [c['id'] for c in body['channels']]
        assert ids == ['ch_a_facebook']
        assert 'ch_b_fb' not in ids and 'ch_b_ig' not in ids

        # Negative control: querying another tenant's channel ID is refused with 403
        r_for = client_a.get(f'{B}/soc/integrations?channel_id=ch_b_fb')
        assert r_for.status_code == 403
        assert r_for.get_json()['code'] == 'channel_not_owned'
    finally:
        _close_store(app_a)

    # Unmapped tenant gets honest not_connected (zero foreign channels)
    app_c, client_c, _, _ = _make_app(tmp_path, monkeypatch, 'tenant-c', OWNER_B, KEY_B, owner_map=omap)
    try:
        rc = client_c.get(f'{B}/soc/integrations')
        assert rc.status_code == 200
        bc = rc.get_json()
        assert bc['connected'] is False
        assert bc['state'] == 'not_connected'
        assert bc['channels'] == []
        assert client_c.get(f'{B}/soc/integrations?channel_id=ch_a_facebook').status_code == 403
    finally:
        _close_store(app_c)

    # Missing owner map fails closed
    missing = tmp_path / 'no-such-map.json'
    app_m, client_m, _, _ = _make_app(tmp_path, monkeypatch, 'tenant-a', OWNER_A, KEY_A, owner_map=missing)
    try:
        rm = client_m.get(f'{B}/soc/integrations')
        assert rm.status_code == 200
        bm = rm.get_json()
        assert bm['connected'] is False
        assert bm['owner_map_status'] == 'refused'
        assert bm['channels'] == []
        assert client_m.get(f'{B}/soc/integrations?channel_id=ch_a_facebook').status_code == 403
    finally:
        _close_store(app_m)


def test_soc_posts_includes_feed_inbound_and_uploads_manifest_with_tenant_guard(tmp_path, monkeypatch):
    app, client, db_dir, up_dir = _make_app(tmp_path, monkeypatch, 'tenant-a', OWNER_A, KEY_A)
    try:
        fi_dir = db_dir / 'feed-inbound'
        fi_dir.mkdir(parents=True, exist_ok=True)
        (fi_dir / 'social.json').write_text(json.dumps({
            'schema': 'feed-inbound/1',
            'source': 'social',
            'tenant': 'tenant-a',
            'generated_at': '2026-12-11T01:55:00Z',
            'items': [{
                'id': 'p1',
                'title': 'Spring attic tip',
                'state': 'draft',
                'platforms': ['facebook'],
                'caption': 'Keep your attic sealed this spring.',
                'image_url': '/uploads/image-gen/spring.png',
            }],
        }), encoding='utf-8')

        img_dir = up_dir / 'image-gen'
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / 'manifest.json').write_text(json.dumps({
            'tenant': 'tenant-a',
            'items': [{
                'id': 'img1',
                'title': 'Crew truck hero shot',
                'url': '/uploads/image-gen/truck.png',
                'created_at': '2026-12-11T01:50:00Z',
            }],
        }), encoding='utf-8')

        r = client.get(f'{B}/soc/posts')
        assert r.status_code == 200
        posts = r.get_json()['posts']
        ids = {p['id'] for p in posts}
        assert 'feed:p1' in ids
        assert 'img:img1' in ids

        # Negative control: mismatched tenant in feed-inbound/social.json is refused/ignored
        (fi_dir / 'social.json').write_text(json.dumps({
            'tenant': 'tenant-b',
            'items': [{'id': 'leak1', 'title': 'Tenant B secret post', 'state': 'draft'}],
        }), encoding='utf-8')
        r2 = client.get(f'{B}/soc/posts')
        assert r2.status_code == 200
        ids2 = {p['id'] for p in r2.get_json()['posts']}
        assert 'feed:leak1' not in ids2
    finally:
        _close_store(app)


def test_brand_kit_merges_company_db_colors_and_voice_with_uploads(tmp_path, monkeypatch):
    app, client, _db_dir, _up_dir = _make_app(tmp_path, monkeypatch, 'tenant-a', OWNER_A, KEY_A)
    try:
        # Seed company record with brand colors + tagline/story in business.db
        cr = client.post(f'{B}/company', json={
            'data': {
                'name': 'Alpha Spray Foam',
                'brand': {
                    'primary': '#006FD6',
                    'secondary': '#0F172A',
                    'tagline': 'Seal it once, save for decades.',
                    'voice': {
                        'traits': ['Direct', 'Local', 'Trustworthy'],
                        'like': 'Plain-spoken tradesman who backs every quote.',
                        'avoid': 'Hype or buzzwords',
                    },
                },
            }
        })
        assert cr.status_code == 201

        r = client.get(f'{B}/brand-kit')
        assert r.status_code == 200
        bk = r.get_json()
        assert bk['empty'] is False
        hexes = [c['hex'] for c in bk['colors']]
        assert '#006FD6' in hexes and '#0F172A' in hexes
        assert bk['voice']['traits'] == ['Direct', 'Local', 'Trustworthy']
        assert any(m['label'] == 'Tagline' and 'Seal it once' in m['text'] for m in bk['voice']['messaging'])

        # Negative control: build_brand_kit refuses a store whose tenant != requested tenant
        from services.biz.brand_kit import build_brand_kit
        store_a = app.extensions['biz']['store']
        leaked = build_brand_kit('tenant-b', uploads_dir=tmp_path / 'empty-up', store=store_a)
        assert leaked['colors'] == []
        assert leaked['voice'] == {}
        assert leaked['empty'] is True
    finally:
        _close_store(app)


def test_social_manifest_and_feed_inbound_refuse_symlinks(tmp_path, monkeypatch):
    app, client, db_dir, up_dir = _make_app(tmp_path, monkeypatch, 'tenant-a', OWNER_A, KEY_A)
    try:
        outside = tmp_path / 'outside-secret.json'
        outside.write_text(json.dumps({
            'tenant': 'tenant-a',
            'items': [{
                'id': 'sym1',
                'title': 'Symlinked secret',
                'url': '/uploads/image-gen/sym.png',
                'state': 'draft',
            }],
        }), encoding='utf-8')

        img_dir = up_dir / 'image-gen'
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / 'manifest.json').symlink_to(outside)

        fi_dir = db_dir / 'feed-inbound'
        fi_dir.mkdir(parents=True, exist_ok=True)
        (fi_dir / 'social.json').symlink_to(outside)

        r = client.get(f'{B}/soc/posts')
        assert r.status_code == 200
        ids = {p['id'] for p in r.get_json()['posts']}
        assert 'img:sym1' not in ids
        assert 'feed:sym1' not in ids
    finally:
        _close_store(app)


def test_soc_integrations_feed_inbound_slice_positive_and_negative_controls(tmp_path, monkeypatch):
    # 1. Positive control: allstate slice with 1 channel (POSTIZ_OWNER_MAP unset)
    app_all, client_all, db_all, _ = _make_app(tmp_path, monkeypatch, 'allstate', OWNER_A, KEY_A)
    try:
        fi_all = db_all / 'feed-inbound'
        fi_all.mkdir(parents=True, exist_ok=True)
        (fi_all / 'social-channels.json').write_text(json.dumps({
            'schema': 'feed-inbound/1',
            'source': 'postiz-owner-map',
            'tenant': 'allstate',
            'generated_at': '2026-12-11T03:30:00Z',
            'channels': [
                {'id': 'cmx3he06f0001mr8n0xqb4dak', 'name': 'Allstate Spray Foam FB', 'platform': 'facebook', 'status': 'connected'},
            ],
        }), encoding='utf-8')

        r = client_all.get(f'{B}/soc/integrations')
        assert r.status_code == 200
        body = r.get_json()
        assert body['connected'] is True
        assert body['state'] == 'connected'
        assert body['source'] == 'feed_inbound_slice'
        assert 'owner_map_status' not in body
        assert len(body['channels']) == 1
        assert body['channels'][0]['id'] == 'cmx3he06f0001mr8n0xqb4dak'
        assert body['channels'][0]['platform'] == 'facebook'

        # Own channel_id succeeds; foreign channel_id is 403
        assert client_all.get(f'{B}/soc/integrations?channel_id=cmx3he06f0001mr8n0xqb4dak').status_code == 200
        assert client_all.get(f'{B}/soc/integrations?channel_id=foreign_chan_999').status_code == 403
    finally:
        _close_store(app_all)

    # 2. Negative control 1: test-dev slice with 0 channels -> clean not_connected (NOT owner_map_status=refused)
    app_td, client_td, db_td, _ = _make_app(tmp_path, monkeypatch, 'test-dev', OWNER_B, KEY_B)
    try:
        fi_td = db_td / 'feed-inbound'
        fi_td.mkdir(parents=True, exist_ok=True)
        (fi_td / 'social-channels.json').write_text(json.dumps({
            'schema': 'feed-inbound/1',
            'source': 'postiz-owner-map',
            'tenant': 'test-dev',
            'generated_at': '2026-12-11T03:30:00Z',
            'channels': [],
        }), encoding='utf-8')

        r0 = client_td.get(f'{B}/soc/integrations')
        assert r0.status_code == 200
        b0 = r0.get_json()
        assert b0['connected'] is False
        assert b0['state'] == 'not_connected'
        assert b0['channels'] == []
        assert b0['source'] == 'feed_inbound_slice'
        assert 'owner_map_status' not in b0
        assert 'error' not in b0

        # 3. Negative control 2: cross-tenant slice (tenant="allstate" inside test-dev's db) -> REFUSED
        (fi_td / 'social-channels.json').write_text(json.dumps({
            'schema': 'feed-inbound/1',
            'source': 'postiz-owner-map',
            'tenant': 'allstate',
            'generated_at': '2026-12-11T03:30:00Z',
            'channels': ['cmx3he06f0001mr8n0xqb4dak'],
        }), encoding='utf-8')

        rx = client_td.get(f'{B}/soc/integrations')
        assert rx.status_code == 200
        bx = rx.get_json()
        assert bx['connected'] is False
        assert bx['channels'] == []
        assert bx['slice_status'] == 'refused'
        assert 'mismatch' in bx['error']
        assert client_td.get(f'{B}/soc/integrations?channel_id=cmx3he06f0001mr8n0xqb4dak').status_code == 403
    finally:
        _close_store(app_td)


def test_soc_integrations_feed_inbound_slice_refuses_symlink(tmp_path, monkeypatch):
    # 4. Negative control 3: symlink social-channels.json -> REFUSED by Anchored O_NOFOLLOW
    app, client, db_dir, _ = _make_app(tmp_path, monkeypatch, 'allstate', OWNER_A, KEY_A)
    try:
        outside = tmp_path / 'outside-social-channels.json'
        outside.write_text(json.dumps({
            'schema': 'feed-inbound/1',
            'tenant': 'allstate',
            'channels': ['cmx3he06f0001mr8n0xqb4dak'],
        }), encoding='utf-8')

        fi_dir = db_dir / 'feed-inbound'
        fi_dir.mkdir(parents=True, exist_ok=True)
        (fi_dir / 'social-channels.json').symlink_to(outside)

        r = client.get(f'{B}/soc/integrations')
        assert r.status_code == 200
        body = r.get_json()
        assert body['connected'] is False
        assert body['channels'] == []
        assert body['slice_status'] == 'refused'
        assert 'refused' in body['error']
        assert client.get(f'{B}/soc/integrations?channel_id=cmx3he06f0001mr8n0xqb4dak').status_code == 403
    finally:
        _close_store(app)


def test_soc_integrations_feed_inbound_slice_never_falls_back_to_raw_id(tmp_path, monkeypatch):
    # Host 186: when a slice entry has no name/handle (or is a bare id string),
    # never leak the raw channel id as display name; use a neutral platform label.
    app, client, db_dir, _ = _make_app(tmp_path, monkeypatch, 'allstate', OWNER_A, KEY_A)
    try:
        fi_dir = db_dir / 'feed-inbound'
        fi_dir.mkdir(parents=True, exist_ok=True)
        (fi_dir / 'social-channels.json').write_text(json.dumps({
            'schema': 'feed-inbound/1',
            'source': 'postiz-owner-map',
            'tenant': 'allstate',
            'generated_at': '2026-12-11T04:05:00Z',
            'channels': [
                {'id': 'x', 'platform': 'social', 'status': 'connected'},
                {'id': 'y', 'platform': 'facebook', 'status': 'connected'},
                'z',
            ],
        }), encoding='utf-8')

        r = client.get(f'{B}/soc/integrations')
        assert r.status_code == 200
        body = r.get_json()
        assert body['connected'] is True
        by_id = {c['id']: c for c in body['channels']}
        assert by_id['x']['name'] != 'x'
        assert by_id['x']['name'] == 'Social account'
        assert by_id['y']['name'] != 'y'
        assert by_id['y']['name'] == 'Facebook account'
        assert by_id['z']['name'] != 'z'
        assert by_id['z']['name'] == 'Social account'
    finally:
        _close_store(app)

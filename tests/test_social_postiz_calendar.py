"""Postiz calendar slice: tenant-side read-only calendar + platform-filtered integrations.

Positive controls (own slice -> own Facebook items) and negative controls (no channels, no slice,
cross-tenant slice, foreign channel item, wrong platform, stale slice, symlink, out-of-window).
"""
import json
import os
from datetime import datetime, timedelta, timezone

from tests.test_biz_wave1b_social_brand import B, KEY_A, KEY_B, OWNER_A, OWNER_B, _close_store, _make_app

CH = 'cmfakechannel000000000001'
CH_IG = 'cmfakechannel000000000002'
CH_OTHER = 'cmforeignchannel00000000009'


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _write(db, name, obj):
    fi = db / 'feed-inbound'
    fi.mkdir(parents=True, exist_ok=True)
    (fi / name).write_text(json.dumps(obj), encoding='utf-8')


def _channels(db, tenant, rows):
    _write(db, 'social-channels.json', {'schema': 'feed-inbound/1', 'tenant': tenant,
                                        'as_of': _iso(datetime.now(timezone.utc)), 'channels': rows})


def _calendar(db, tenant, items, channels=None, as_of=None):
    _write(db, 'social-calendar.json', {'schema': 'feed-inbound/1', 'tenant': tenant,
                                        'as_of': as_of or _iso(datetime.now(timezone.utc)),
                                        'channels': channels or [], 'items': items})


def _item(cid=CH, platform='facebook', state='QUEUE', days=3, text='<p>Winter special &amp; more</p>', iid='p1'):
    return {'id': iid, 'group': 'g-' + iid, 'channel_id': cid, 'platform': platform, 'state': state,
            'publish_at': _iso(datetime.now(timezone.utc) + timedelta(days=days)), 'preview': text}


def _get_cal(client, days=10):
    f = datetime.now(timezone.utc).date()
    t = f + timedelta(days=days)
    r = client.get(f'{B}/soc/calendar?from={f}&to={t}')
    assert r.status_code == 200, r.get_json()
    return r.get_json()['postiz_items']


def test_calendar_returns_own_facebook_items_only(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _channels(db, 'acme', [{'id': CH, 'platform': 'social', 'status': 'connected'},
                               {'id': CH_IG, 'platform': 'instagram', 'status': 'connected'}])
        _calendar(db, 'acme', [
            _item(),                                        # own facebook: kept
            _item(cid=CH_IG, platform='instagram', iid='p2'),  # own but not facebook: filtered
            _item(cid=CH_OTHER, iid='p3'),                  # facebook but NOT this tenant's channel: dropped
            _item(days=900, iid='p4'),                      # outside the window: dropped
        ])
        pi = _get_cal(c)
        assert pi['state'] == 'connected'
        assert pi['platforms'] == ['facebook']
        assert [i['id'] for i in pi['items']] == ['p1']
        it = pi['items'][0]
        assert it['state'] == 'scheduled' and it['platform'] == 'facebook' and it['channel_id'] == CH
        assert it['preview'] == 'Winter special & more'     # tags stripped, entities decoded
        assert list(pi['days'].values())[0][0]['id'] == 'p1'
    finally:
        _close_store(app)


def test_no_channels_is_not_connected(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _calendar(db, 'acme', [_item()])                    # items exist but no channel slice: nothing is shown
        pi = _get_cal(c)
        assert pi['state'] == 'not_connected' and pi['items'] == []
    finally:
        _close_store(app)


def test_missing_calendar_slice_is_not_synced_not_an_error(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _channels(db, 'acme', [{'id': CH, 'platform': 'facebook', 'status': 'connected'}])
        pi = _get_cal(c)
        assert pi['state'] == 'not_synced' and pi['items'] == []
    finally:
        _close_store(app)


def test_cross_tenant_slice_is_refused(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'beta', OWNER_B, KEY_B)
    try:
        _channels(db, 'beta', [{'id': CH, 'platform': 'facebook', 'status': 'connected'}])
        _calendar(db, 'acme', [_item()])                    # another tenant's slice dropped into this cell
        pi = _get_cal(c)
        assert pi['state'] == 'unknown' and pi['items'] == []
        assert 'mismatch' in pi['error']
    finally:
        _close_store(app)


def test_stale_slice_is_refused_not_shown(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _channels(db, 'acme', [{'id': CH, 'platform': 'facebook', 'status': 'connected'}])
        _calendar(db, 'acme', [_item()], as_of=_iso(datetime.now(timezone.utc) - timedelta(days=2)))
        pi = _get_cal(c)
        assert pi['state'] == 'unknown' and pi['items'] == [] and 'stale' in pi['error']
    finally:
        _close_store(app)


def test_symlinked_slice_is_refused(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _channels(db, 'acme', [{'id': CH, 'platform': 'facebook', 'status': 'connected'}])
        outside = tmp_path / 'outside.json'
        outside.write_text(json.dumps({'schema': 'feed-inbound/1', 'tenant': 'acme',
                                       'as_of': _iso(datetime.now(timezone.utc)), 'items': [_item()]}))
        os.symlink(outside, db / 'feed-inbound' / 'social-calendar.json')
        pi = _get_cal(c)
        assert pi['state'] == 'unknown' and pi['items'] == []
    finally:
        _close_store(app)


def test_garbage_slice_is_a_clean_answer_not_a_500(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _channels(db, 'acme', [{'id': CH, 'platform': 'facebook', 'status': 'connected'}])
        (db / 'feed-inbound' / 'social-calendar.json').write_text('{not json', encoding='utf-8')
        f = datetime.now(timezone.utc).date()
        r = c.get(f'{B}/soc/calendar?from={f}&to={f + timedelta(days=5)}')
        assert r.status_code == 200
        assert r.get_json()['postiz_items']['state'] == 'unknown'
        assert 'Traceback' not in r.get_data(as_text=True)
    finally:
        _close_store(app)


def test_platform_setting_extends_the_filter(tmp_path, monkeypatch):
    monkeypatch.setenv('SOC_CALENDAR_PLATFORMS', 'facebook,instagram')
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        _channels(db, 'acme', [{'id': CH, 'platform': 'facebook', 'status': 'connected'},
                               {'id': CH_IG, 'platform': 'instagram', 'status': 'connected'}])
        _calendar(db, 'acme', [_item(), _item(cid=CH_IG, platform='instagram', iid='p2')])
        assert {i['id'] for i in _get_cal(c)['items']} == {'p1', 'p2'}
    finally:
        _close_store(app)


def test_integrations_platform_filter_uses_the_hosts_real_provider(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        # the channels slice only knows 'social' (no provider meta); the calendar slice knows the provider
        _channels(db, 'acme', [{'id': CH, 'platform': 'social', 'status': 'connected'},
                               {'id': CH_IG, 'platform': 'social', 'status': 'connected'}])
        _calendar(db, 'acme', [], channels=[{'id': CH, 'platform': 'facebook'}, {'id': CH_IG, 'platform': 'instagram'}])
        body = c.get(f'{B}/soc/integrations?platform=facebook').get_json()
        assert [x['id'] for x in body['channels']] == [CH] and body['connected'] is True
        none = c.get(f'{B}/soc/integrations?platform=tiktok').get_json()
        assert none['channels'] == [] and none['connected'] is False and none['state'] == 'not_connected'
        assert len(c.get(f'{B}/soc/integrations').get_json()['channels']) == 2   # no filter = unchanged
    finally:
        _close_store(app)


def test_integrations_without_a_slice_is_not_connected_with_no_key(tmp_path, monkeypatch):
    app, c, db, _ = _make_app(tmp_path, monkeypatch, 'acme', OWNER_A, KEY_A)
    try:
        body = c.get(f'{B}/soc/integrations?platform=facebook').get_json()
        assert body['connected'] is False and body['channels'] == []
        assert 'api' not in json.dumps(body).lower() or 'key' not in json.dumps(body).lower()
    finally:
        _close_store(app)

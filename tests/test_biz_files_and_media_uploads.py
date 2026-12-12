"""Positive + negative isolation tests for GET /api/biz/v1/files & GET /api/biz/v1/media/uploads (Batch 2B, host 093)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from flask import Flask

from routes.biz import biz_bp
from services.biz.store import BizStore


@pytest.fixture
def biz_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'test-dev')
    monkeypatch.setenv('AGENT_API_KEY', 'test-agent-key-093')
    monkeypatch.setenv('CANVAS_REQUIRE_AUTH', 'true')
    db_dir = tmp_path / 'db'
    uploads_dir = tmp_path / 'uploads'
    uploads_dir.mkdir(parents=True)
    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))

    app = Flask(__name__)
    app.config['TESTING'] = True
    app.config['BIZ_DB_DIR'] = str(db_dir)
    app.config['BRAND_KIT_UPLOADS_DIR'] = str(uploads_dir)
    app.register_blueprint(biz_bp)

    store = BizStore(db_dir, tenant='test-dev')
    return app, store, uploads_dir


def _auth():
    return {'X-Agent-Key': 'test-agent-key-093'}


def test_files_list_empty_and_populated_and_tenant_isolated(biz_app):
    app, store, _uploads = biz_app
    client = app.test_client()

    # Empty state
    r0 = client.get('/api/biz/v1/files', headers=_auth())
    assert r0.status_code == 200
    d0 = r0.get_json()
    assert d0['files'] == []
    assert d0['total'] == 0

    # Store a valid PNG for test-dev
    png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32
    meta = store.put_file(png, name='job-photo.png', by='test')

    # Defense-in-depth: DB trigger refuses inserting a foreign-tenant row at all
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError, match='tenant'):
        with store._tx() as conn:
            conn.execute(
                'INSERT INTO files(id, tenant, content_type, size, name, created_at, created_by, source) '
                'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                ('f' * 64, 'other-tenant', 'image/png', 10, 'secret-other.png', '2026-12-12T00:00:00Z', 'other', None),
            )

    r1 = client.get('/api/biz/v1/files', headers=_auth())
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1['total'] == 1
    assert len(d1['files']) == 1
    assert d1['files'][0]['id'] == meta['id']
    assert d1['files'][0]['name'] == 'job-photo.png'
    assert all(f['name'] != 'secret-other.png' for f in d1['files'])

    # Negative control: cross-tenant query param MUST be refused (400)
    r_bad = client.get('/api/biz/v1/files?tenant=other-tenant', headers=_auth())
    assert r_bad.status_code == 400

    # Negative control: unauthenticated request MUST be refused (401)
    r_unauth = client.get('/api/biz/v1/files')
    assert r_unauth.status_code == 401


def test_media_uploads_list_excludes_dotfiles_secrets_and_symlinks(biz_app, tmp_path: Path):
    app, _store, uploads = biz_app
    client = app.test_client()

    # Empty state
    r0 = client.get('/api/biz/v1/media/uploads', headers=_auth())
    assert r0.status_code == 200
    assert r0.get_json()['empty'] is True

    # Real uploads
    (uploads / 'logo-main.png').write_bytes(b'png')
    (uploads / 'proposal.pdf').write_bytes(b'pdf')
    (uploads / 'clip.mp3').write_bytes(b'mp3')
    # Forbidden: dotfile, secret-named file, symlink escaping uploads/
    (uploads / '.api-usage.jsonl').write_text('{}\n')
    (uploads / 'my-secret-token.txt').write_text('nope\n')
    outside = tmp_path / 'outside.txt'
    outside.write_text('outside-secret')
    os.symlink(str(outside), str(uploads / 'escape.txt'))

    r1 = client.get('/api/biz/v1/media/uploads', headers=_auth())
    assert r1.status_code == 200
    d1 = r1.get_json()
    names = {it['name'] for it in d1['items']}
    assert names == {'logo-main.png', 'proposal.pdf', 'clip.mp3'}
    assert d1['counts']['image'] == 1
    assert d1['counts']['doc'] == 1
    assert d1['counts']['audio'] == 1
    assert 'escape.txt' not in names
    assert '.api-usage.jsonl' not in names
    assert 'my-secret-token.txt' not in names

    # Negative control: cross-tenant query param refused (400)
    r_bad = client.get('/api/biz/v1/media/uploads?tenant=hrsf', headers=_auth())
    assert r_bad.status_code == 400

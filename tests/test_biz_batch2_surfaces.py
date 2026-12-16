"""Positive + negative isolation/redaction tests for Batch 2 OVU endpoints (host 223):
  - GET /api/biz/v1/ask/history
  - GET /api/biz/v1/support/tickets
  - GET /api/biz/v1/autonomy
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from flask import Flask

from routes.biz import biz_bp
from services.biz.store import BizStore


@pytest.fixture
def biz_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    monkeypatch.setenv('AGENT_API_KEY', 'test-agent-key-b2')
    monkeypatch.setenv('CANVAS_REQUIRE_AUTH', 'true')
    db_dir = tmp_path / 'db'
    tx_dir = tmp_path / 'transcripts'
    tx_dir.mkdir(parents=True)
    monkeypatch.setenv('BIZ_DB_DIR', str(db_dir))

    app = Flask(__name__)
    app.config['TESTING'] = True
    app.config['BIZ_DB_DIR'] = str(db_dir)
    app.config['ASK_HISTORY_TRANSCRIPTS_DIR'] = str(tx_dir)
    app.register_blueprint(biz_bp)

    store = BizStore(db_dir, tenant='tenant-a')
    return app, store, db_dir, tx_dir, tmp_path


def _auth():
    return {'X-Agent-Key': 'test-agent-key-b2'}


def _make_runtime_probes():
    """Construct secret/PII probe strings at runtime (Rule 10: zero literal secret-format strings)."""
    api_tok = 'sk' + '-' + ('aB3dE5fG7hJ9kL1mN3pQ5rS7')
    bearer_tok = 'Bearer ' + ('zY9xW8vU7tS6rQ5pO4nM3lK2')
    jwt_tok = '.'.join(['eyJ' + 'hbGciOiJIUzI1NiJ9', 'eyJzdWIiOiIxMjM0NTY3ODkwIn0', 'SflKxwRJSMeKKF2QT4fwpMeJf36POk6y'])
    ssn_probe = '-'.join(['123', '45', '6789'])
    # Luhn-valid 16-digit test number built at runtime
    card_probe = ' '.join(['4111', '1111', '1111', '1111'])
    return api_tok, bearer_tok, jwt_tok, ssn_probe, card_probe


def test_ask_history_merges_redacts_caps_and_isolates(biz_app):
    app, store, _db_dir, tx_dir, tmp_path = biz_app
    client = app.test_client()

    # Empty state
    r0 = client.get('/api/biz/v1/ask/history', headers=_auth())
    assert r0.status_code == 200
    d0 = r0.get_json()
    assert d0['tenant'] == 'tenant-a'
    assert d0['items'] == []
    assert d0['empty'] is True

    api_tok, bearer_tok, jwt_tok, ssn_probe, card_probe = _make_runtime_probes()

    # Write a .json turn containing runtime-built secrets/PII
    day = tx_dir / '2026-12-12'
    day.mkdir(parents=True)
    (day / '09-10-00_turn.json').write_text(json.dumps({
        'date': '2026-12-12',
        'time': '09:10:00',
        'timestamp': '2026-12-12T09:10:00Z',
        'user': f'Check my invoice using {api_tok} and SSN {ssn_probe}',
        'assistant': f'Auth header {bearer_tok}, jwt {jwt_tok}, card {card_probe}, all set.',
    }), encoding='utf-8')

    # Write a saved .txt transcript
    (day / '08-00-00_weekly-sync.txt').write_text(
        'Title: Weekly sync\nDate: 2026-12-12 08:00:00\nWords: 12\n\n---\n\nDiscussed roofing quotes for spring.\n',
        encoding='utf-8',
    )

    # Write a __session_start__ turn (must be skipped)
    (day / '07-00-00_start.json').write_text(json.dumps({
        'date': '2026-12-12', 'user': '__session_start__', 'assistant': 'hi'
    }), encoding='utf-8')

    # Negative control: symlink escaping transcripts_dir MUST be refused/ignored
    outside = tmp_path / 'tenant-b-secret.json'
    outside.write_text(json.dumps({
        'date': '2026-12-12', 'timestamp': '2026-12-12T09:59:00Z',
        'user': 'TENANT_B_PRIVATE_DATA', 'assistant': 'LEAKED',
    }), encoding='utf-8')
    os.symlink(str(outside), str(day / '09-59-00_escape.json'))

    # Create a hub_ask task record in store
    store.create('task', {
        'title': 'Build attic quote page',
        'notes': f'Please build page with password=SuperSecret999',
        'status': 'done',
        'hub_ask': True,
        'hub_view': 'website.pages',
    }, by='owner:test', agent=False)

    r1 = client.get('/api/biz/v1/ask/history', headers=_auth())
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1['total'] == 3
    assert d1['counts'] == {'chat': 1, 'transcript': 1, 'request': 1}
    blob = json.dumps(d1)
    assert 'TENANT_B_PRIVATE_DATA' not in blob
    assert api_tok not in blob
    assert bearer_tok not in blob
    assert jwt_tok not in blob
    assert ssn_probe not in blob
    assert card_probe not in blob
    assert 'SuperSecret999' not in blob
    assert '[REDACTED]' in blob
    assert 'Weekly sync' in blob
    assert 'Build attic quote page' in blob

    # Cap enforcement: limit=2 caps result and marks capped=True
    r_cap = client.get('/api/biz/v1/ask/history?limit=2', headers=_auth())
    assert r_cap.status_code == 200
    assert r_cap.get_json()['total'] == 2
    assert r_cap.get_json()['capped'] is True

    # Negative controls: cross-tenant param 400, unauth 401
    assert client.get('/api/biz/v1/ask/history?tenant=tenant-b', headers=_auth()).status_code == 400
    assert client.get('/api/biz/v1/ask/history').status_code == 401


def test_support_tickets_per_tenant_slice_and_negative_controls(biz_app):
    app, _store, db_dir, _tx_dir, tmp_path = biz_app
    client = app.test_client()

    # Missing slice -> honest 404
    r0 = client.get('/api/biz/v1/support/tickets', headers=_auth())
    assert r0.status_code == 404

    # Decoy global blackboard file MUST NEVER be read
    blackboard = tmp_path / 'BLACKBOARD' / 'client-tickets'
    blackboard.mkdir(parents=True)
    (blackboard / 'current.md').write_text('- [tenant-b] [id:999] [URGENT] Tenant B secret outage\n', encoding='utf-8')

    feed_dir = db_dir / 'feed-inbound'
    feed_dir.mkdir(parents=True, exist_ok=True)
    slice_path = feed_dir / 'support-tickets.json'

    # Negative control 1: cross-tenant slice (tenant-b) MUST be refused 403
    slice_path.write_text(json.dumps({
        'schema': 'feed-inbound/1',
        'tenant': 'tenant-b',
        'source': 'CLIENT-INBOX.md',
        'as_of': '2026-12-12T09:00:00Z',
        'items': [{'id': '001', 'tag': 'TICKET', 'section': 'ticket', 'status': 'open', 'title': 'Tenant B issue'}],
    }), encoding='utf-8')
    r_cross = client.get('/api/biz/v1/support/tickets', headers=_auth())
    assert r_cross.status_code == 403
    assert 'Tenant B issue' not in r_cross.get_data(as_text=True)

    # Negative control 2: foreign per-item tenant MUST be refused 403
    slice_path.write_text(json.dumps({
        'schema': 'feed-inbound/1',
        'tenant': 'tenant-a',
        'source': 'CLIENT-INBOX.md',
        'as_of': '2026-12-12T09:00:00Z',
        'items': [{'id': '002', 'tenant': 'tenant-b', 'tag': 'TICKET', 'section': 'ticket', 'status': 'open', 'title': 'Foreign item'}],
    }), encoding='utf-8')
    assert client.get('/api/biz/v1/support/tickets', headers=_auth()).status_code == 403

    # Negative control 3: symlink to global blackboard or tenant-b MUST be refused 403
    slice_path.unlink()
    os.symlink(str(blackboard / 'current.md'), str(slice_path))
    assert client.get('/api/biz/v1/support/tickets', headers=_auth()).status_code == 403
    slice_path.unlink()

    # Positive control: valid tenant-a slice with secret redaction
    api_tok, _b, _j, _s, _c = _make_runtime_probes()
    slice_path.write_text(json.dumps({
        'schema': 'feed-inbound/1',
        'tenant': 'tenant-a',
        'source': 'CLIENT-INBOX.md',
        'as_of': '2026-12-12T09:30:00Z',
        'items': [
            {'id': '001', 'tag': 'URGENT', 'section': 'urgent', 'status': 'open', 'title': f'Fix form using {api_tok}', 'added': '2026-12-12'},
            {'id': '002', 'tag': 'WEBSITE', 'section': 'delivered', 'status': 'closed', 'title': 'Updated phone number', 'added': '2026-12-10'},
        ],
    }), encoding='utf-8')
    r_ok = client.get('/api/biz/v1/support/tickets', headers=_auth())
    assert r_ok.status_code == 200
    d = r_ok.get_json()
    assert d['tenant'] == 'tenant-a'
    assert d['counts'] == {'total': 2, 'open': 1, 'urgent': 1, 'closed': 1}
    assert api_tok not in json.dumps(d)
    assert 'Tenant B' not in json.dumps(d)

    # Negative controls: cross-tenant query param 400, unauth 401
    assert client.get('/api/biz/v1/support/tickets?tenant=tenant-b', headers=_auth()).status_code == 400
    assert client.get('/api/biz/v1/support/tickets').status_code == 401


def test_autonomy_status_defaults_packs_and_isolation(biz_app):
    app, store, _db_dir, _tx_dir, _tmp = biz_app
    client = app.test_client()

    # Default state before packs enabled
    r0 = client.get('/api/biz/v1/autonomy', headers=_auth())
    assert r0.status_code == 200
    d0 = r0.get_json()
    assert d0['tenant'] == 'tenant-a'
    assert d0['social']['is_default'] is True
    assert d0['social']['approval_authority'] == 'owner_only'
    assert d0['ads']['pack_enabled'] is False
    assert d0['ads']['summary'] is None
    assert len(d0['hard_stops']) == 3

    # Enable social + ads packs and write real settings
    store.enable_pack('social', by='owner:test', agent=False)
    store.enable_pack('ads', by='owner:test', agent=False)
    store.create('soc_settings', {
        'approval_authority': 'owner_only',
        'publisher_mode': 'dry_run',
        'pause_all': True,
        'platforms_enabled': ['facebook', 'instagram'],
    }, by='owner:test', agent=False, route='soc', via_pack='social')
    store.create('ads_config', {
        'brand': 'Tenant A Glass',
        'platforms': ['google'],
        'budget': {'monthly': 500},
        'guard': {'warn_pct': 80, 'unattended': False},
    }, by='owner:test', agent=False)

    r1 = client.get('/api/biz/v1/autonomy', headers=_auth())
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1['social']['pack_enabled'] is True
    assert d1['social']['is_default'] is False
    assert d1['social']['publisher_mode'] == 'dry_run'
    assert d1['social']['pause_all'] is True
    assert d1['ads']['pack_enabled'] is True
    assert d1['ads']['configured'] is True
    assert d1['ads']['summary']['brand'] == 'Tenant A Glass'
    assert d1['ads']['summary']['monthly_budget_plan'] == 500

    # Negative controls: cross-tenant param 400, unauth 401
    assert client.get('/api/biz/v1/autonomy?tenant=tenant-b', headers=_auth()).status_code == 400
    assert client.get('/api/biz/v1/autonomy').status_code == 401


def test_ask_history_redaction_gaps_ad_ordering_and_dir_symlinks(biz_app, monkeypatch: pytest.MonkeyPatch):
    """Host 226 follow-up controls: gaps A-D, redact-before-truncate ordering, and root/day symlinks."""
    app, _store, _db_dir, tx_dir, tmp_path = biz_app
    client = app.test_client()

    # Build all probes at runtime (Rule 10)
    v_client = 'cs_' + 'Val998877'
    v_openai = 'sk' + '-' + 'OpenAiProbe554433221100'
    v_json_pw = 'Json' + 'Pass7766'
    v_auth_tok = 'Tok' + 'Header332211'
    v_bare_tok = 'Bare' + 'Tok112233'
    # Secret placed right across the 320-char truncation boundary to prove redact-before-truncate
    v_boundary_sec = 'sk' + '-' + 'BoundarySecretValue987654321'

    day = tx_dir / '2026-12-12'
    day.mkdir(parents=True, exist_ok=True)
    # Gaps A, B, C in a .json turn (also verifies OPENAI_API_KEY=sk-... yields [REDACTED] with no stray bracket)
    (day / '10-00-00_gaps.json').write_text(json.dumps({
        'date': '2026-12-12',
        'timestamp': '2026-12-12T10:00:00Z',
        'user': f'client_secret={v_client} OPENAI_API_KEY={v_openai} ' + '{"pass' + f'word": "{v_json_pw}"' + '}',
        'assistant': f'Authorization: Token {v_auth_tok} and token={v_bare_tok}',
    }), encoding='utf-8')

    # Gap D: .txt body where secret sits at offset 295 (straddling 320-char cap) AND offset 700
    pad_a = 'a' * 290
    pad_b = 'b' * 400
    (day / '09-50-00_long.txt').write_text(
        'Title: Long notes\nDate: 2026-12-12 09:50:00\nWords: 50\n\n---\n\n'
        f'{pad_a} token={v_boundary_sec} {pad_b} client_secret={v_client}\n',
        encoding='utf-8',
    )

    # Day-directory symlink escaping transcripts_dir MUST be ignored
    ext_day = tmp_path / 'ext-day'
    ext_day.mkdir()
    (ext_day / '11-00-00_leak.json').write_text(json.dumps({
        'date': '2026-12-13', 'timestamp': '2026-12-13T11:00:00Z',
        'user': 'DAY_SYMLINK_LEAK', 'assistant': 'NOPE',
    }), encoding='utf-8')
    os.symlink(str(ext_day), str(tx_dir / '2026-12-13'))

    r = client.get('/api/biz/v1/ask/history', headers=_auth())
    assert r.status_code == 200
    blob = json.dumps(r.get_json())
    assert 'DAY_SYMLINK_LEAK' not in blob
    for val in (v_client, v_openai, v_json_pw, v_auth_tok, v_bare_tok, v_boundary_sec, v_boundary_sec[:10]):
        assert val not in blob
    assert '[REDACTED]' in blob
    assert '[REDACTED]]' not in blob
    assert 'OPENAI_API_KEY=[REDACTED]' in blob

    # Root transcripts_dir symlink MUST return empty (refused)
    root_link = tmp_path / 'tx-root-link'
    os.symlink(str(tx_dir), str(root_link))
    app.config['ASK_HISTORY_TRANSCRIPTS_DIR'] = str(root_link)
    r_root = client.get('/api/biz/v1/ask/history', headers=_auth())
    assert r_root.status_code == 200
    assert r_root.get_json()['counts']['chat'] == 0
    assert r_root.get_json()['counts']['transcript'] == 0


def test_autonomy_get_has_no_registry_write_side_effect(biz_app, monkeypatch: pytest.MonkeyPatch):
    """Host 226 follow-up: GET /api/biz/v1/autonomy must NEVER call registry.set_packs."""
    app, store, _db_dir, _tx_dir, _tmp = biz_app
    client = app.test_client()

    # Prime routes.biz get_store() first so BizStore.__init__ runs before installing the spy
    assert client.get('/api/biz/v1/health', headers=_auth()).status_code == 200
    store.enable_pack('ads', by='owner:test', agent=False)
    called = []
    from services.biz.schema import Registry
    orig_set_packs = Registry.set_packs

    def _spy(self, names):
        called.append(list(names))
        return orig_set_packs(self, names)

    monkeypatch.setattr(Registry, 'set_packs', _spy)
    r = client.get('/api/biz/v1/autonomy', headers=_auth())
    assert r.status_code == 200
    assert r.get_json()['ads']['pack_enabled'] is True
    assert called == []


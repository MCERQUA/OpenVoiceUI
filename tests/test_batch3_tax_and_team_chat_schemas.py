"""Positive + negative schema tests for Batch 3 core schemas (host 223):
  - invoice & cost_entry optional tax_amount / tax_rate fields
  - tax_filing core schema (tracking only, never files or pays)
  - team_message core schema (read-only in Phase 1 Hub)
"""
from __future__ import annotations

from pathlib import Path

import pytest

from services.biz.schema import SchemaError
from services.biz.store import BizStore


@pytest.fixture
def store(tmp_path: Path) -> BizStore:
    return BizStore(tmp_path / 'db', tenant='test-dev')


def test_invoice_and_cost_entry_optional_tax_fields(store: BizStore):
    # Backwards compatible: invoice & cost_entry without tax fields still valid
    inv0 = store.create('invoice', {'number': 'INV-100', 'amount': 500.0, 'status': 'sent'}, by='owner:test', agent=False)
    assert inv0['data']['number'] == 'INV-100'

    # With optional tax_amount + tax_rate
    inv1 = store.create('invoice', {
        'number': 'INV-101', 'amount': 1080.0, 'tax_amount': 80.0, 'tax_rate': 8.0, 'status': 'paid',
    }, by='owner:test', agent=False)
    assert inv1['data']['tax_amount'] == 80.0
    assert inv1['data']['tax_rate'] == 8.0

    cost0 = store.create('cost_entry', {'kind': 'material', 'amount': 200.0}, by='owner:test', agent=False)
    assert cost0['data']['kind'] == 'material'

    cost1 = store.create('cost_entry', {
        'kind': 'material', 'amount': 216.0, 'tax_amount': 16.0, 'tax_rate': 8.0, 'description': 'Foam drums',
    }, by='owner:test', agent=False)
    assert cost1['data']['tax_amount'] == 16.0

    # Negative control: out-of-range tax_rate (> 100 or < 0) refused
    with pytest.raises(SchemaError):
        store.create('invoice', {'number': 'INV-BAD', 'tax_rate': 150}, by='owner:test', agent=False)
    with pytest.raises(SchemaError):
        store.create('cost_entry', {'kind': 'other', 'amount': 10, 'tax_rate': -5}, by='owner:test', agent=False)


def test_tax_filing_schema_positive_and_negative(store: BizStore):
    rec = store.create('tax_filing', {
        'period': '2026-Q4',
        'jurisdiction': 'Arizona TPT',
        'due_on': '2027-01-20',
        'status': 'upcoming',
        'amount_due': 412.50,
        'tax_collected': 500.00,
        'tax_paid': 87.50,
        'notes': 'Tracking reminder only',
    }, by='owner:test', agent=False)
    assert rec['data']['period'] == '2026-Q4'
    assert rec['data']['status'] == 'upcoming'

    listed = store.list('tax_filing')
    assert len(listed['records']) == 1

    # Negative controls: missing required field & invalid status enum refused
    with pytest.raises(SchemaError):
        store.create('tax_filing', {'period': '2026-Q4'}, by='owner:test', agent=False)
    with pytest.raises(SchemaError):
        store.create('tax_filing', {'period': '2026-Q4', 'jurisdiction': 'AZ', 'status': 'auto_submitted'}, by='owner:test', agent=False)


def test_team_message_schema_positive_and_negative(store: BizStore):
    person = store.create('person', {'name': 'Sam Crew', 'role': 'Installer', 'active': True}, by='owner:test', agent=False)
    msg = store.create('team_message', {
        'thread_id': 'job-402',
        'thread_title': 'Job #402 Oak St',
        'sender_person_id': person['id'],
        'sender_name': 'Sam Crew',
        'body': 'Arrived on site with 4 drums of closed-cell.',
        'channel': 'hub',
        'sent_at': '2026-12-12T09:00:00Z',
    }, by='owner:test', agent=False)
    assert msg['data']['thread_id'] == 'job-402'
    assert msg['data']['channel'] == 'hub'

    # Negative controls: missing required body & invalid channel enum refused
    with pytest.raises(SchemaError):
        store.create('team_message', {'thread_id': 't1', 'sender_name': 'Sam'}, by='owner:test', agent=False)
    with pytest.raises(SchemaError):
        store.create('team_message', {'thread_id': 't1', 'sender_name': 'Sam', 'body': 'Hi', 'channel': 'pigeon'}, by='owner:test', agent=False)

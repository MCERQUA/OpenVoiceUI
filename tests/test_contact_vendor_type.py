"""Positive + negative controls for contact.type='vendor' schema addition (#10 Vendors, host 093)."""
from pathlib import Path
import pytest
from services.biz.store import BizStore, SchemaError


def test_contact_accepts_vendor_and_supplier_and_rejects_bogus(tmp_path: Path):
    store = BizStore(tmp_path / 'db', tenant='test-dev')
    v = store.create('contact', {'name': 'Apex Foam Supply', 'type': 'vendor', 'phone': '555-0100'}, by='test')
    assert v['data']['type'] == 'vendor'
    s = store.create('contact', {'name': 'Regional Insulation Dist', 'type': 'supplier'}, by='test')
    assert s['data']['type'] == 'supplier'

    # Negative control: invalid enum value must still be rejected
    with pytest.raises(SchemaError):
        store.create('contact', {'name': 'Bad Type Co', 'type': 'not_a_real_role'}, by='test')

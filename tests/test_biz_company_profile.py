"""Company-level profile in the one company record (default-schemas/core/company.json).

The Hub's "Your company" section reads and writes the tenant's single `company` record through the
generic /api/biz/v1/company routes (tenant fixed by the container, audited in the timeline). These tests
cover the added company-level fields only: manufacturers/products, assemblies, crews/rigs, insurance and
licences, warranty, minimum charge. Building dimensions are NOT company data and must stay out.
"""
from tests.test_biz_backend import (  # noqa: F401  (fixtures)
    B, _create, app_client, client, env, dirs, owner, anon, AG, KEY_A, OWNER)

PROFILE = {
    'name': 'Acme Spray Foam',
    'preferred_products': [
        {'manufacturer': 'Demilec', 'product': 'Heatlok HFO Pro', 'product_id': '', 'kind': 'closed-cell'},
        {'manufacturer': 'Lapolla', 'product': 'free text product', 'product_id': 'lib-123', 'kind': 'open-cell'},
    ],
    'standard_assemblies': [
        {'name': 'Attic floor', 'applies_to': 'attic', 'product': 'open-cell', 'target_r_value': 38},
    ],
    'services': ['Spray foam', 'Attic top-ups'],
    'service_area': ['Phoenix', 'Mesa'],
    'crew_count': 3, 'rig_count': 2,
    'license_no': 'ROC 123456',
    'licenses': [{'kind': 'Contractor', 'number': 'C-9', 'state': 'AZ', 'expires': '2027-06-30'}],
    'insurance': [{'kind': 'General liability', 'carrier': 'Acme Mutual', 'policy_no': 'GL-77', 'expires': '2027-01-31'}],
    'warranty_terms': '10 years on workmanship.',
    'min_job_charge': 850,
    'travel_terms': 'Free within 30 miles.',
    'deposit_percent': 25, 'quote_valid_days': 30,
}


def test_full_profile_round_trips(client, owner):
    r = _create(client, 'company', PROFILE)
    assert r.status_code == 201, r.get_json()
    rec = r.get_json()
    got = client.get(f'{B}/company').get_json()['records'][0]
    assert got['data']['preferred_products'][1]['product_id'] == 'lib-123'
    assert got['data']['min_job_charge'] == 850 and got['data']['rig_count'] == 2
    r = client.patch(f"{B}/company/{rec['id']}", json={'data': {'crew_count': 4}}, headers={'If-Match': str(rec['version'])})
    assert r.status_code == 200 and r.get_json()['data']['crew_count'] == 4
    assert r.get_json()['data']['warranty_terms'] == '10 years on workmanship.'   # untouched fields kept
    tl = client.get(f"{B}/company/{rec['id']}/timeline").get_json()['events']
    assert len(tl) >= 2                                                           # create + update audited


def test_bad_values_refused(client, owner):
    for bad in ({'crew_count': 'three'}, {'crew_count': 1.5}, {'min_job_charge': -5},
                {'deposit_percent': 150}, {'preferred_products': ['not an object']},
                {'insurance': {'kind': 'x'}}):
        r = _create(client, 'company', {'name': 'X', **bad})
        assert r.status_code == 422, (bad, r.status_code)


def test_no_building_dimensions_in_company_schema(client, owner):
    fields = client.get(f'{B}/schema').get_json()['collections']['company']['fields']
    for banned in ('wall_height', 'ceiling_height', 'square_feet', 'sqft', 'thickness', 'building'):
        assert not any(banned in k for k in fields), banned


def test_unauthenticated_refused(client, anon):
    assert client.get(f'{B}/company').status_code == 401
    assert _create(client, 'company', {'name': 'x'}).status_code == 401


def test_cross_tenant_negative(client, owner, env):
    """Tenant B's company profile is invisible and unwritable from tenant A's container."""
    from services.biz.store import BizStore
    other = BizStore(env['b'], 'tenant-b')
    try:
        b_rec = other.create('company', {'name': 'B Foam', 'min_job_charge': 111}, by='test')
    finally:
        other.close()
    # A sees no company, never B's
    assert client.get(f'{B}/company').get_json()['records'] == []
    assert client.get(f"{B}/company/{b_rec['id']}").status_code == 404
    r = client.patch(f"{B}/company/{b_rec['id']}", json={'data': {'min_job_charge': 1}}, headers={'If-Match': '1'})
    assert r.status_code == 404
    # naming a tenant is refused outright
    assert client.get(f'{B}/company', query_string={'tenant': 'tenant-b'}).status_code == 400
    assert client.put(f'{B}/company', json={'tenant': 'tenant-b', 'data': {'name': 'x'}}).status_code in (400, 404, 405)
    # A's own write does not touch B
    assert _create(client, 'company', {'name': 'A Foam', 'min_job_charge': 900}).status_code == 201
    other = BizStore(env['b'], 'tenant-b')
    try:
        recs = other.list('company')
        recs = recs['records'] if isinstance(recs, dict) else recs
        assert len(recs) == 1 and recs[0]['data']['min_job_charge'] == 111
    finally:
        other.close()

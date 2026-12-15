"""Read-only per-tenant Quoting API (/api/biz/v1/quoting/...): routes/biz_quoting.py + services/biz/quoting_view.py.

What must hold:
  * each container reads ONLY its own business's quoting files; a session of another business is 403,
    a platform operator / admin login that is allowlisted but not an owner is 403 (owner-only), and a
    tenant parameter is 400;
  * a field with no real source is null + a reason (never 0), and status flips to "unknown";
  * dollar figures are the issued quote snapshot's own numbers, never recomputed;
  * no write verb does anything (405 on the quoting routes, 404 where generic shapes catch it);
  * the estimate image is a real PNG of the requested size, and a job with no issued quote gets 409.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os

import pytest

from tests.test_biz_feed import B, KEY, OWNER, Container, clerk, platform  # noqa: F401

Q = f'{B}/quoting'
OPERATOR = 'user_operator_x'        # allowlisted on every business, but an operator (PUSH_NON_OWNER_USER_IDS)
ADMIN = 'user_platform_admin_x'     # platform admin, allowlisted


def _job(jid, name, *, updated, sections=True, quote_total=None, activity=(), extra=None):
    job = {
        'id': jid, 'created_at': '2026-01-02T10:00:00Z', 'updated_at': updated, 'status': 'gathering',
        'customer': {'name': name, 'phone': '555-0100', 'email': f'{jid.lower()}@example.test',
                     'address': '1 Sample Road, Sampletown'},
        'site': {'structure_type': 'sample shop', 'dimensions': '30 x 40 ft'},
        'sections': [{'id': 'roof-deck', 'name': 'roof deck', 'product': 'closed_cell', 'area_sqft': 1000.0}]
        if sections else [],
        'adders': [],
        'provenance': {'section:roof-deck.area_sqft': {'value': 1000.0, 'at': '2026-01-03T10:00:00Z'}}
        if sections else {},
        'quotes': [],
        'activity': list(activity),
    }
    if quote_total is not None:
        job['quotes'] = [
            {'no': 'Q1', 'issued_at': '2026-01-04T10:00:00Z', 'ratecard_version': 'rc-1', 'subtotal': 999.0,
             'adders_total': 0.0, 'total': 999.0, 'superseded_by': 'Q2', 'supersedes': [], 'adders': [],
             'lines': [{'name': 'roof deck', 'product': 'closed_cell', 'quantity': 1.0, 'unit': 'bf',
                        'rate': 999.0, 'amount': 999.0}]},
            {'no': 'Q2', 'issued_at': '2026-01-05T10:00:00Z', 'ratecard_version': 'rc-1',
             'subtotal': quote_total + 100.0, 'adders_total': 100.0, 'total': quote_total,
             'discount': {'percent': 5, 'amount': 61.11}, 'superseded_by': None, 'supersedes': ['Q1'],
             'adders': [{'label': 'Flash the purlins', 'amount': 100.0}],
             'lines': [{'name': 'roof deck', 'product': 'closed_cell', 'quantity': 2000.0, 'unit': 'bf',
                        'rate': 1.11, 'amount': 1123.45}]},
        ]
    job.update(extra or {})
    return job


def _seed_workspace(root, tenant, *, projection=True, company=True):
    """A fictional business's quoting workspace (fixtures only)."""
    (root / 'business').mkdir(parents=True)
    (root / 'quoting').mkdir()
    tag = tenant.upper()
    jobs = [
        _job(f'JOB-{tag}-0001', f'Customer One of {tenant}', updated='2026-01-06T10:00:00Z', quote_total=1162.34,
             activity=[{'type': 'sent', 'at': '2026-01-06T09:00:00Z', 'quote': 'Q2'}],
             extra={'hcp_id': f'cus_{tenant}_1'}),
        _job(f'JOB-{tag}-0002', f'Customer Two of {tenant}', updated='2026-01-07T10:00:00Z'),
        _job(f'JOB-{tag}-0003', '', updated='2026-01-05T10:00:00Z', sections=False),
    ]
    (root / 'business' / 'jobs.json').write_text(json.dumps({'jobs': jobs}))
    (root / 'quoting' / 'ratecard.json').write_text(json.dumps({
        'version': 'rc-1', 'currency': 'USD',
        'products': {'closed_cell': {'label': 'Closed cell spray foam', 'rate': 1.11}}}))
    if company:
        (root / 'quoting' / 'company.json').write_text(json.dumps({
            'company': {'name': f'{tenant} Insulation LLC', 'phone': '(555) 010-0000',
                        'email': f'office@{tenant}.example', 'web': f'{tenant}.example',
                        'address': '9 Business Way, Sampletown'},
            'estimate_validity_days': 7}))
    if projection:
        (root / 'quoting' / 'dashboard.json').write_text(json.dumps({
            'schema': 'quoting_dashboard_v1', 'generated_at': '2026-01-08T00:00:00Z',
            'jobs': {
                f'JOB-{tag}-0001': {'gaps': [], 'crew': {'employees': 2, 'days': 2}},
                f'JOB-{tag}-0002': {'gaps': [{'code': 'sections', 'text': 'Which sections are we spraying?',
                                              'severity': 'bad'}],
                                    'crew': {'employees': 3, 'days': 1}},
                f'JOB-{tag}-0003': {'gaps': [{'code': 'name', 'text': 'Customer name?', 'severity': 'warn'}],
                                    'crew': {'employees': 2, 'days': 1}},
            }}))
    return root


class QContainer(Container):
    """A container whose allowlist also carries an operator and a platform admin (as hosted businesses do)."""

    @contextlib.contextmanager
    def inside(self):
        import services.auth as auth
        with super().inside():
            saved = (auth._ALLOWED_USER_IDS, auth._PLATFORM_ADMIN_USER_IDS)
            auth._ALLOWED_USER_IDS = {OWNER[self.tenant], OPERATOR, ADMIN}
            auth._PLATFORM_ADMIN_USER_IDS = {ADMIN}
            try:
                yield
            finally:
                auth._ALLOWED_USER_IDS, auth._PLATFORM_ADMIN_USER_IDS = saved


def _snapshot(root):
    out = {}
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            out[os.path.relpath(p, root)] = hashlib.sha256(open(p, 'rb').read()).hexdigest()
    return out


@pytest.fixture()
def qworld(tmp_path, platform, clerk):
    made = {}
    for key, tenant in (('a', 'tenant-a'), ('b', 'tenant-b')):
        c = QContainer(tenant, tmp_path / 'clients', platform, clerk)
        ws = _seed_workspace(tmp_path / 'clients' / tenant / 'workspace', tenant)
        c.env.update({'BIZ_QUOTING_WORKSPACE': str(ws),
                      'ALLOWED_USER_IDS': ','.join([OWNER[tenant], OPERATOR, ADMIN]),
                      'PUSH_NON_OWNER_USER_IDS': OPERATOR, 'PLATFORM_ADMIN_USER_IDS': ADMIN})
        c.ws = ws
        c.app.config['QUOTING_USAGE_LOG'] = str(tmp_path / 'clients' / tenant / 'usage' / '.api-usage.jsonl')
        made[key] = c
    yield made
    for c in made.values():
        c.close()


# ── isolation and who may read ──────────────────────────────────────────────────────────────────────

def test_each_business_sees_only_its_own_jobs(qworld):
    a, b = qworld['a'], qworld['b']
    ra = a.owner('GET', f'{Q}/jobs')
    rb = b.owner('GET', f'{Q}/jobs')
    assert ra.status_code == 200 and rb.status_code == 200
    ids_a = {it['id'] for it in ra.get_json()['items']}
    ids_b = {it['id'] for it in rb.get_json()['items']}
    assert ids_a == {'JOB-TENANT-A-0001', 'JOB-TENANT-A-0002', 'JOB-TENANT-A-0003'}
    assert ids_b == {'JOB-TENANT-B-0001', 'JOB-TENANT-B-0002', 'JOB-TENANT-B-0003'}
    assert 'tenant-b' not in json.dumps(ra.get_json()) and 'tenant-a' not in json.dumps(rb.get_json())


def test_another_businesss_owner_session_gets_nothing(qworld):
    a, b = qworld['a'], qworld['b']
    for path in (f'{Q}/jobs', f'{Q}/jobs/JOB-TENANT-A-0001', f'{Q}/jobs/JOB-TENANT-A-0001/estimate.png'):
        r = a.call('GET', path, as_user=OWNER['tenant-b'])
        assert r.status_code == 403, (path, r.status_code)
        body = r.get_data(as_text=True)
        assert 'Customer One' not in body and 'JOB-TENANT-A' not in body
    # and the other way round
    r = b.call('GET', f'{Q}/jobs', as_user=OWNER['tenant-a'])
    assert r.status_code == 403


def test_another_businesss_agent_key_gets_nothing(qworld):
    r = qworld['a'].call('GET', f'{Q}/jobs', agent_key=KEY['tenant-b'])
    assert r.status_code == 403
    assert 'Customer' not in r.get_data(as_text=True)


@pytest.mark.parametrize('who', [OPERATOR, ADMIN])
def test_an_allowlisted_operator_or_platform_admin_is_not_the_owner(qworld, who):
    a = qworld['a']
    for path in (f'{Q}/jobs', f'{Q}/jobs/JOB-TENANT-A-0001', f'{Q}/jobs/JOB-TENANT-A-0001/estimate.png'):
        r = a.call('GET', path, as_user=who)
        assert r.status_code == 403, (who, path, r.status_code)
        assert r.get_json()['error'] == 'owner_only'
        assert 'Customer One' not in r.get_data(as_text=True)


def test_the_businesss_own_agent_may_read(qworld, tmp_path):
    r = qworld['a'].agent('GET', f'{Q}/jobs')
    assert r.status_code == 200
    assert len(r.get_json()['items']) == 3
    rows = [json.loads(x) for x in (tmp_path / 'clients' / 'tenant-a' / 'usage' / '.api-usage.jsonl').read_text().splitlines()]
    assert rows[-1]['api'] == 'quoting' and rows[-1]['tenant'] == 'tenant-a' and rows[-1]['rc'] == 200


def test_a_tenant_parameter_is_refused(qworld):
    for path in (f'{Q}/jobs?tenant=tenant-b', f'{Q}/jobs/JOB-TENANT-B-0001?tenant=tenant-b'):
        r = qworld['a'].owner('GET', path)
        assert r.status_code == 400 and 'tenant_param_refused' in json.dumps(r.get_json())
        assert 'Customer' not in r.get_data(as_text=True)
    r = qworld['a'].owner('GET', f'{Q}/jobs', headers={'X-Tenant': 'tenant-b'})
    assert r.status_code == 400


def test_unauthenticated_is_401(qworld):
    r = qworld['a'].call('GET', f'{Q}/jobs')
    assert r.status_code == 401


def test_a_job_id_from_the_other_business_is_not_found_here(qworld):
    r = qworld['a'].owner('GET', f'{Q}/jobs/JOB-TENANT-B-0001')
    assert r.status_code == 404 and r.get_json()['status'] == 'unknown'


# ── read-only ───────────────────────────────────────────────────────────────────────────────────────

# Only GET routes exist under /quoting. A write verb on a registered path is 405 from the router; a shape the
# generic collection routes catch (/<collection>/<rid>[/archive]) is 404 "No such collection" because "quoting" is
# not a collection. Either way nothing is written: not the workspace, not the business store.
@pytest.mark.parametrize('method,path,code', [
    ('POST', f'{Q}/jobs', 405), ('PUT', f'{Q}/jobs', 405), ('DELETE', f'{Q}/jobs', 405),
    ('POST', f'{Q}/jobs/JOB-TENANT-A-0001', 405), ('PUT', f'{Q}/jobs/JOB-TENANT-A-0001', 405),
    ('DELETE', f'{Q}/jobs/JOB-TENANT-A-0001', 405), ('POST', f'{Q}/jobs/JOB-TENANT-A-0001/estimate.png', 405),
    ('PATCH', f'{Q}/jobs', 404), ('PATCH', f'{Q}/jobs/JOB-TENANT-A-0001', 405),
    ('POST', f'{Q}/jobs/JOB-TENANT-A-0001/send', 404), ('POST', f'{Q}/jobs/JOB-TENANT-A-0001/archive', 404),
    ('POST', Q, 404),
])
def test_no_write_verb_does_anything(qworld, method, path, code):
    a = qworld['a']
    before = _snapshot(a.ws)
    r = a.owner(method, path, json={})
    assert r.status_code == code, (method, path, r.status_code, r.get_data(as_text=True)[:200])
    r2 = a.agent(method, path, json={})
    assert r2.status_code == code
    assert _snapshot(a.ws) == before
    assert a.owner('GET', f'{B}/quoting').status_code == 404            # "quoting" never became a collection


# ── honest values ───────────────────────────────────────────────────────────────────────────────────

def test_list_fields_and_sort(qworld):
    r = qworld['a'].owner('GET', f'{Q}/jobs?limit=2&sort=-updated_at')
    j = r.get_json()
    assert j['status'] == 'unknown' and j['reason'].startswith('contact_name:')   # job 0003 has no name
    assert j['total'] == 3 and [it['id'] for it in j['items']] == ['JOB-TENANT-A-0002', 'JOB-TENANT-A-0001']
    one = next(it for it in qworld['a'].owner('GET', f'{Q}/jobs').get_json()['items']
               if it['id'] == 'JOB-TENANT-A-0001')
    assert one == {
        'id': 'JOB-TENANT-A-0001', 'job_ref': 'JOB-TENANT-A-0001', 'contact_name': 'Customer One of tenant-a',
        'stage': 'preliminary_sent', 'hcp_id': 'cus_tenant-a_1', 'hcp_estimate_no': None, 'open_gaps_count': 0,
        'crew_minutes_2': 2, 'days': 2, 'updated_at': '2026-01-06T10:00:00Z', 'record_status': 'gathering',
        'reasons': {'hcp_estimate_no': 'no Housecall Pro estimate number recorded on the job'},
    }
    asc = qworld['a'].owner('GET', f'{Q}/jobs?sort=updated_at').get_json()['items']
    assert asc[0]['id'] == 'JOB-TENANT-A-0003'


@pytest.mark.parametrize('qs', ['limit=0', 'limit=999', 'limit=x', 'sort=name', 'sort=-total'])
def test_bad_list_params_are_400(qworld, qs):
    assert qworld['a'].owner('GET', f'{Q}/jobs?{qs}').status_code == 400


def test_a_missing_name_is_null_with_a_reason_and_status_unknown(qworld):
    j = qworld['a'].owner('GET', f'{Q}/jobs').get_json()
    three = next(it for it in j['items'] if it['id'] == 'JOB-TENANT-A-0003')
    assert three['contact_name'] is None
    assert 'no customer name' in three['reasons']['contact_name']
    assert three['stage'] == 'lead'
    assert j['status'] == 'unknown' and 'contact_name' in j['reason']


def test_no_projection_means_null_gaps_and_crew_never_zero(qworld):
    a = qworld['a']
    os.replace(a.ws / 'quoting' / 'dashboard.json', a.ws / 'quoting' / 'dashboard.json.off')
    j = a.owner('GET', f'{Q}/jobs').get_json()
    assert j['status'] == 'unknown' and 'dashboard.json' in j['reason']
    for it in j['items']:
        assert it['open_gaps_count'] is None and it['crew_minutes_2'] is None and it['days'] is None
        assert 'dashboard.json' in it['reasons']['open_gaps_count']
    d = a.owner('GET', f'{Q}/jobs/JOB-TENANT-A-0002').get_json()
    assert d['open_gaps'] is None and d['crew'] == {'minutes_2': None, 'days': None}
    assert d['status'] == 'unknown'


def test_a_stale_projection_is_not_trusted(qworld):
    a = qworld['a']
    p = a.ws / 'quoting' / 'dashboard.json'
    doc = json.loads(p.read_text())
    doc['generated_at'] = '2026-01-06T12:00:00Z'      # after job 0001, before job 0002 changed
    p.write_text(json.dumps(doc))
    items = {it['id']: it for it in a.owner('GET', f'{Q}/jobs').get_json()['items']}
    assert items['JOB-TENANT-A-0001']['crew_minutes_2'] == 2
    assert items['JOB-TENANT-A-0002']['crew_minutes_2'] is None
    assert 'stale' in items['JOB-TENANT-A-0002']['reasons']['crew_minutes_2']


def test_detail_copies_the_issued_quote_and_never_recomputes(qworld):
    d = qworld['a'].owner('GET', f'{Q}/jobs/JOB-TENANT-A-0001').get_json()
    # Q2 is the live quote; its total (1162.34) is NOT the sum of its lines + adders (1223.45): copied, not computed
    assert d['totals'] == {'currency': 'USD', 'amount': 1162.34, 'subtotal': 1262.34,
                           'discount': {'percent': 5, 'amount': 61.11}}
    assert d['line_items'] == [
        {'desc': 'roof deck — Closed cell spray foam', 'qty': 2000.0, 'unit': 'bf', 'amount': 1123.45},
        {'desc': 'Flash the purlins', 'qty': None, 'unit': None, 'amount': 100.0},
    ]
    assert d['estimate'] == {'quote_no': 'Q2', 'issued_at': '2026-01-05T10:00:00Z', 'ratecard_version': 'rc-1',
                             'valid_until': '2026-01-12'}
    assert d['crew'] == {'minutes_2': 2, 'days': 2}
    assert d['open_gaps'] == []
    assert [h['stage'] for h in d['stage_history']] == ['lead', 'quoting', 'preliminary_sent']
    assert d['contact']['phone'] == '555-0100'
    assert d['status'] == 'ok', d['reason']


def test_detail_without_an_issued_quote_has_null_money(qworld):
    d = qworld['a'].owner('GET', f'{Q}/jobs/JOB-TENANT-A-0002').get_json()
    assert d['line_items'] is None and d['totals'] is None
    assert 'no issued quote' in d['reasons']['totals']
    assert d['open_gaps'] == [{'code': 'sections', 'text': 'Which sections are we spraying?', 'severity': 'bad'}]
    assert d['stage'] == 'quoting' and d['status'] == 'unknown'


def test_no_quoting_workspace_is_unknown_and_empty_not_an_error(qworld, tmp_path):
    a = qworld['a']
    a.env['BIZ_QUOTING_WORKSPACE'] = str(tmp_path / 'nowhere')
    r = a.owner('GET', f'{Q}/jobs')
    assert r.status_code == 200
    assert r.get_json() == {'items': [], 'total': 0, 'status': 'unknown',
                            'reason': 'no quoting workspace in this container'}


def test_an_empty_jobs_template_without_a_quoting_engine_is_unknown_not_ok(qworld, tmp_path):
    a = qworld['a']
    bare = tmp_path / 'bare-workspace'
    (bare / 'business').mkdir(parents=True)
    (bare / 'business' / 'jobs.json').write_text('{"jobs": []}')       # the template every workspace starts with
    a.env['BIZ_QUOTING_WORKSPACE'] = str(bare)
    j = a.owner('GET', f'{Q}/jobs').get_json()
    assert j['items'] == [] and j['status'] == 'unknown' and 'quoting/ not found' in j['reason']
    os.symlink(qworld['b'].ws / 'quoting', bare / 'quoting')          # a symlinked engine dir is not one
    j = a.owner('GET', f'{Q}/jobs').get_json()
    assert j['status'] == 'unknown' and j['items'] == []


def test_a_symlinked_jobs_file_is_refused(qworld, tmp_path):
    a, b = qworld['a'], qworld['b']
    jobs = a.ws / 'business' / 'jobs.json'
    os.replace(jobs, a.ws / 'business' / 'jobs.json.real')
    os.symlink(b.ws / 'business' / 'jobs.json', jobs)       # point at the OTHER business's record
    j = a.owner('GET', f'{Q}/jobs').get_json()
    assert j['items'] == [] and j['status'] == 'unknown' and 'refused' in j['reason']


# ── the estimate image ──────────────────────────────────────────────────────────────────────────────

def test_estimate_png_is_a_real_png_of_the_requested_size(qworld):
    from PIL import Image
    a = qworld['a']
    r = a.owner('GET', f'{Q}/jobs/JOB-TENANT-A-0001/estimate.png?w=1080&h=1350&mono=1')
    assert r.status_code == 200 and r.mimetype == 'image/png'
    img = Image.open(io.BytesIO(r.data))
    assert img.size == (1080, 1350) and img.mode == 'L'
    r2 = a.owner('GET', f'{Q}/jobs/JOB-TENANT-A-0001/estimate.png?w=540&h=675&mono=0')
    img2 = Image.open(io.BytesIO(r2.data))
    assert img2.size == (540, 675) and img2.mode == 'RGB'


@pytest.mark.parametrize('qs', ['w=10', 'h=99999', 'mono=2', 'w=abc'])
def test_estimate_png_bad_params_are_400(qworld, qs):
    assert qworld['a'].owner('GET', f'{Q}/jobs/JOB-TENANT-A-0001/estimate.png?{qs}').status_code == 400


def test_estimate_png_without_an_issued_quote_is_409_not_an_invented_image(qworld):
    r = qworld['a'].owner('GET', f'{Q}/jobs/JOB-TENANT-A-0002/estimate.png')
    assert r.status_code == 409 and r.get_json()['error'] == 'no_issued_quote'

"""Legacy canvas `_data` stores through the importer (services/biz/importer_canvas.py).

Cases come from the brief and the design (section 10 migration, 4.3 lead read-through, section 8 walls), not
from the code: a mapping that does not fit the live schema is refused whole and writes nothing; one person
in two stores is one contact; links resolve only to earlier entries; the job-number counter is seeded to the
highest number already used; a lead store is never copied into business.db; a re-run adds nothing; a dry run
leaves every byte of the live db dir unchanged; tenant A's mapping or files cannot reach tenant B's. All data
here is synthetic.
"""
import copy
import json
import os
import subprocess
import sys

import pytest

from services.biz import importer, importer_canvas
from services.biz.store import BizStore

D = 'openvoiceui/canvas-pages/_data/'
MAP = 'openclaw/workspace/biz-pages/import-mapping.json'

STORES = {
    D + 'shop-intakes.json': [
        {'id': 'in-1', 'name': 'Test Person One', 'phone': '1 555 010 0001', 'email': 'one@example.test',
         'jobNumber': '26001', 'status': 'new', 'companyCamStatus': 'not_exported'},
    ],
    D + 'shop-customers.json': [
        # same person: a different phone shape, same email -> merged into the intake's contact
        {'id': 9001, 'name': 'Test Person One', 'phone': '555-010-9999', 'email': 'ONE@example.test',
         'city': 'Testville', 'notes': 'from the old page'},
        {'id': 9002, 'name': 'Test Person Two', 'phone': '', 'email': ''},
    ],
    D + 'shop-leads.json': [{'id': 'lead-1', 'name': 'Inbound', 'phone': '5550100003', 'service': 'Foam'}],
    D + 'shop-estimates.json': [
        {'id': 'E1', 'customerName': 'test person one', 'status': 'In-Progress', 'jobNumber': '26002',
         'contractPrice': '7589', 'areas': [{'name': 'Walls', 'sqft': 1151, 'thickness': 2, 'bdft': 2302}],
         'laborHours': 8, 'createdAt': '2026-08-30T00:23:44.752Z'},
        {'id': 'E2', 'customerName': 'Nobody Known', 'status': 'weird-status', 'jobNumber': '26002'},
    ],
    D + 'shop-inventory.json': {
        'products': [{'id': 'p30', 'r': 30, 'width': '15 in', 'bags': 4}],
        'log': [{'id': 'L1', 'productId': 'p30', 'qty': -1, 'note': 'used', 'at': '2026-08-29T21:45:51.524Z'},
                {'id': 'L2', 'productId': 'nope', 'qty': 2, 'at': '2026-08-29T21:46:00Z'}],
        'meta': {'startingBags': 0},
    },
    D + 'shop-calendar.json': {'events': [{'id': 1787955599729, 'date': '2026-08-28', 'type': 'estimate',
                                           'time': '08:00', 'duration': 2}]},
}

MAPPING = {
    'format': 'jambot-canvas-data-mapping/1',
    'stores': [
        {'store': 'shop-intakes', 'collection': 'contact', 'unmapped_to': 'notes',
         'dedupe': [{'path': 'phone', 'transform': 'digits', 'min_len': 7, 'last': 10},
                    {'path': 'email', 'transform': 'lower'}],
         'fields': {'name': 'name', 'phone': 'phone', 'email': 'email', 'type': {'const': 'residential'}}},
        {'store': 'shop-customers', 'collection': 'contact', 'unmapped_to': 'notes',
         'dedupe': [{'path': 'phone', 'transform': 'digits', 'min_len': 7, 'last': 10},
                    {'path': 'email', 'transform': 'lower'}],
         'fields': {'name': 'name', 'phone': 'phone', 'email': 'email', 'city': 'city', 'notes': 'notes'}},
        {'store': 'shop-leads', 'collection': 'lead',
         'fields': {'name': 'name', 'phone': 'phone', 'service': 'service'}},
        {'store': 'shop-estimates', 'collection': 'estimate',
         'fields': {'title': {'first': ['project', 'customerName'], 'default': 'Estimate'},
                    'status': {'path': 'status', 'map': {'in-progress': 'accepted', 'open': 'draft'},
                               'default': 'draft'},
                    'total': 'contractPrice',
                    'contact_id': {'ref': 'shop-customers', 'path': 'customerName', 'on': 'name'},
                    'areas': {'path': 'areas', 'each': {'name': 'name', 'sqft': 'sqft', 'inches': 'thickness',
                                                        'board_feet': 'bdft'}},
                    'pricing_inputs': {'object': {'labor_hours': 'laborHours'}}}},
        {'store': 'shop-inventory', 'items': 'products', 'collection': 'product',
         'fields': {'name': {'template': 'Attic bag R-{r}'}, 'r_value': 'r', 'size': 'width',
                    'unit': {'const': 'bag'}}},
        {'store': 'shop-inventory', 'items': 'log', 'collection': 'stock_move',
         'fields': {'product_id': {'ref': 'shop-inventory.products', 'path': 'productId'}, 'qty': 'qty',
                    'type': {'const': 'correction'}, 'date': 'at', 'reason': 'note'}},
        {'store': 'shop-calendar', 'items': 'events', 'collection': 'event',
         'fields': {'title': {'first': ['jobName', 'customer'], 'default': 'Event'}, 'date': 'date',
                    'time': 'time', 'type': {'path': 'type', 'map': {'job': 'install'}}}},
    ],
    'counter_seed': [{'counter': 'job_number_{yy}', 'prefix': '{yy}', 'pad': 3,
                      'pattern': '^(?P<yy>\\d{2})(?P<n>\\d{3})$',
                      'from': [{'entry': 'shop-intakes', 'path': 'jobNumber'},
                               {'entry': 'shop-estimates', 'path': 'jobNumber'}]}],
}


def bundle(mapping=None, stores=None):
    out = copy.deepcopy(stores if stores is not None else STORES)
    out[MAP] = copy.deepcopy(mapping if mapping is not None else MAPPING)
    return out


@pytest.fixture()
def store(tmp_path):
    s = BizStore(tmp_path / 'tenant-a' / 'db', 'tenant-a')
    yield s
    s.close()


def _activity(s):
    with s._read() as c:
        return c.execute('SELECT COUNT(*) FROM activity').fetchone()[0]


def _rows(s, coll):
    return s.list(coll, limit=100)['records']


def _by_store(rep):
    return {r['entry']: r for r in rep['canvas_data']['stores']}


# ── happy path ───────────────────────────────────────────────────────────────
def test_mapped_stores_land_where_the_mapping_says(store):
    rep = importer.run(store, bundle(), dry_run=False, expect_tenant='tenant-a')
    st = _by_store(rep)
    # one person in two stores is one contact (matched on email: the phones differ)
    assert (st['shop-intakes']['created'], st['shop-customers']['created'], st['shop-customers']['merged']) == (1, 1, 1)
    contacts = {c['data']['name']: c for c in _rows(store, 'contact')}
    assert sorted(contacts) == ['Test Person One', 'Test Person Two']
    one = contacts['Test Person One']['data']
    assert one['city'] == 'Testville' and one['phone'] == '1 555 010 0001'      # first store wins, gaps filled
    assert 'companyCamStatus' in one['notes'] and 'jobNumber' in one['notes']   # kept, never dropped silently
    assert {c['field'] for c in rep['canvas_data']['conflicts']} >= {'phone', 'email'}
    # leads: a read-through, never copied (design 4.3, ruling 2026-12-03)
    assert st['shop-leads']['skipped'] == 1 and st['shop-leads']['created'] == 0
    assert store.collection_counts().get('lead') is None
    assert rep['canvas_data']['skipped'][0]['collection'] == 'lead'
    # estimate: status mapped, unknown word falls to the mapping's default, link by name, nested lists
    est = {e['data']['title']: e['data'] for e in _rows(store, 'estimate')}
    e1 = est['test person one']
    assert e1['status'] == 'accepted' and e1['total'] == 7589
    assert e1['contact_id'] == contacts['Test Person One']['id']
    assert e1['areas'] == [{'name': 'Walls', 'sqft': 1151, 'inches': 2, 'board_feet': 2302}]
    assert e1['pricing_inputs'] == {'labor_hours': 8}
    assert est['Nobody Known']['status'] == 'draft' and 'contact_id' not in est['Nobody Known']
    # object-shaped store: products, then log moves linked to them; a move for an unknown product is
    # rejected by the schema (required product_id), never linked to a guess
    prod = _rows(store, 'product')
    assert [p['data']['name'] for p in prod] == ['Attic bag R-30']
    moves = _rows(store, 'stock_move')
    assert [(m['data']['qty'], m['data']['product_id'], m['data']['date']) for m in moves] == \
           [(-1, prod[0]['id'], '2026-08-29')]
    assert st['shop-inventory.log']['rejected'] == 1
    assert [r['store'] for r in rep['rejects']] == ['shop-inventory']
    assert st['shop-calendar.events']['created'] == 1
    # the job-number counter: seeded to the highest number already used, the duplicate reported
    seed = rep['canvas_data']['counter_seed']
    assert [(s['counter'], s['max_used'], s['before'], s['after'], s['next']) for s in seed] == \
           [('job_number_26', 2, 0, 2, '26003')]
    assert rep['canvas_data']['collisions'] == {'estimate': {'26002': 2}}
    assert store.counter_next('job_number_26', prefix='26', pad=3)['formatted'] == '26003'


def test_rerun_adds_nothing(store):
    importer.run(store, bundle(), dry_run=False, expect_tenant='tenant-a')
    before_act, before = _activity(store), store.collection_counts()
    rep = importer.run(store, bundle(), dry_run=False, expect_tenant='tenant-a')
    assert sum(v['created'] for v in rep['collections'].values()) == 0
    assert _activity(store) == before_act and store.collection_counts() == before
    assert rep['canvas_data']['counter_seed'][0]['before'] == 2 == rep['canvas_data']['counter_seed'][0]['after']
    assert _by_store(rep)['shop-intakes']['already_imported'] == 1


def test_dry_run_predicts_the_real_run(store):
    dry = importer.run(store, bundle(), dry_run=True, expect_tenant='tenant-a')
    assert store.collection_counts() == {}
    real = importer.run(store, bundle(), dry_run=False, expect_tenant='tenant-a')
    assert dry['canvas_data']['stores'] == real['canvas_data']['stores']
    assert dry['canvas_data']['counter_seed'] == real['canvas_data']['counter_seed']


# ── the mapping is checked against the LIVE schema; a bad one is refused whole ─
def _refused(store, mapping):
    before_act, before = _activity(store), store.collection_counts()
    for dry in (True, False):
        with pytest.raises(importer.ImportRefused) as e:
            importer.run(store, bundle(mapping), dry_run=dry, expect_tenant='tenant-a')
        assert e.value.code == 'mapping_invalid'
    assert _activity(store) == before_act and store.collection_counts() == before
    return e.value.detail['problems']


def test_unknown_collection_is_refused_and_nothing_is_written(store):
    m = copy.deepcopy(MAPPING)
    m['stores'][3]['collection'] = 'c_estimates_old'
    problems = _refused(store, m)
    assert any('unknown collection' in p['problem'] and 'shop-estimates' in p['where'] for p in problems)


def test_unknown_field_is_refused_and_nothing_is_written(store):
    m = copy.deepcopy(MAPPING)
    m['stores'][1]['fields']['x_legacy'] = 'savedAt'          # not in this business's overlay
    m['stores'][4]['fields']['bags_on_hand'] = 'bags'          # not a product field at all
    problems = _refused(store, m)
    where = ' '.join(p['where'] for p in problems)
    assert 'fields.x_legacy' in where and 'fields.bags_on_hand' in where


def test_a_custom_field_the_business_added_is_accepted(store):
    store.add_custom_schema({'collection': 'contact', 'fields': {'x_legacy_id': {'type': 'string'}}}, by='owner')
    m = copy.deepcopy(MAPPING)
    m['stores'][1]['fields']['x_legacy_id'] = {'path': 'id', 'transform': 'str'}
    importer.run(store, bundle(m), dry_run=False, expect_tenant='tenant-a')
    # the intake row came first and had no such id: the merged customer row fills the gap
    assert sorted(c['data'].get('x_legacy_id') for c in _rows(store, 'contact')) == ['9001', '9002']


@pytest.mark.parametrize('mutate, needle', [
    (lambda m: m['stores'].append({'store': 'x', 'collection': 'feed_state', 'fields': {'x': 'y'}}), 'system'),
    (lambda m: m['stores'].append({'store': 'x', 'collection': 'company', 'fields': {'name': 'n'}}), 'single record'),
    (lambda m: m['stores'][3]['fields'].pop('title'), "required field 'title'"),
    (lambda m: m['stores'][3]['fields'].__setitem__('job_id', {'ref': 'shop-calendar.events', 'path': 'x'}),
     'EARLIER'),
    (lambda m: m['stores'][3]['fields'].__setitem__('contact_id', 'customerId'), 'only a ref rule'),
    (lambda m: m['stores'][0].__setitem__('store', '../tenant-b/x'), 'bare store name'),
    (lambda m: m.__setitem__('tenant', 'tenant-b'), 'never names a tenant'),
    (lambda m: m['stores'][0]['fields'].__setitem__('name', {'path': 'name', 'transform': 'eval'}),
     'unknown transform'),
])
def test_other_mapping_errors_are_refused(store, mutate, needle):
    m = copy.deepcopy(MAPPING)
    mutate(m)
    problems = _refused(store, m)
    assert any(needle in p['problem'] or needle in p['where'] for p in problems), problems


def test_staff_only_collection_is_never_an_import_target(store):
    reg = store.registry
    staff = [n for n, s in reg.collections().items() if s.get('staff_only')]
    if not staff:      # no pack enabled here: a staff-only spec is planted on the copy of the registry only
        reg._merged['c_staff_probe'] = {'collection': 'c_staff_probe', 'staff_only': True, 'required': [],
                                        'fields': {'name': {'type': 'string'}}}
        staff = ['c_staff_probe']
    problems = importer_canvas.validate_mapping(
        {'format': importer_canvas.MAPPING_FORMAT,
         'stores': [{'store': 's', 'collection': staff[0], 'fields': {'name': 'name'}}]}, reg)
    assert any('staff surface' in p['problem'] for p in problems)


def test_canvas_store_without_a_mapping_is_reported_not_read(store):
    rep = importer.run(store, copy.deepcopy(STORES), dry_run=True)
    assert all(u['why'].startswith('a canvas _data store needs an import mapping') for u in rep['unmapped'])
    assert sum(v['created'] for v in rep['collections'].values()) == 0


def test_two_mappings_in_one_run_are_refused(store):
    b = bundle()
    b['openclaw/workspace/other/import-mapping.json'] = copy.deepcopy(MAPPING)
    with pytest.raises(importer.ImportRefused) as e:
        importer.run(store, b, dry_run=True)
    assert e.value.code == 'mapping_ambiguous'


# ── tenant isolation: A's mapping or files never reach B's ───────────────────
def _write_tenant(root, stores, mapping):
    for rel, data in stores.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data))
    p = root / MAP
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(mapping))


def test_gather_reads_only_the_tenants_own_files(tmp_path):
    a, b = tmp_path / 'clients' / 'tenant-a', tmp_path / 'clients' / 'tenant-b'
    _write_tenant(a, STORES, MAPPING)
    _write_tenant(b, {D + 'b-secret-customers.json': [{'id': 1, 'name': 'B Customer', 'phone': '5550109999'}]},
                  MAPPING)
    got = importer_canvas.gather_sources(a, MAP)
    assert sorted(got) == sorted(list(STORES) + [MAP])
    # 1. A's mapping naming B's store by a climbing name: refused before any read
    m = copy.deepcopy(MAPPING)
    m['stores'][0]['store'] = '../../tenant-b/openvoiceui/canvas-pages/_data/b-secret-customers'
    (a / MAP).write_text(json.dumps(m))
    with pytest.raises(importer.ImportRefused) as e:
        importer_canvas.gather_sources(a, MAP)
    assert e.value.code == 'path_refused'
    # 2. a symlink planted in A's _data pointing at B's store: refused (no-follow), B's bytes never read
    (a / MAP).write_text(json.dumps(MAPPING))
    (a / D / 'shop-intakes.json').rename(a / D / 'shop-intakes.json.orig')
    os.symlink(b / D / 'b-secret-customers.json', a / D / 'shop-intakes.json')
    with pytest.raises(importer.ImportRefused) as e:
        importer_canvas.gather_sources(a, MAP)
    assert e.value.code == 'path_refused'
    # 3. a mapping path that climbs, or a symlinked mapping: refused
    with pytest.raises(importer.ImportRefused):
        importer_canvas.gather_sources(a, 'openclaw/workspace/../../tenant-b/' + MAP)
    os.replace(a / D / 'shop-intakes.json.orig', a / D / 'shop-intakes.json')
    (a / MAP).rename(a / (MAP + '.orig'))
    os.symlink(b / MAP, a / MAP)
    with pytest.raises(importer.ImportRefused) as e:
        importer_canvas.gather_sources(a, MAP)
    assert e.value.code == 'path_refused'


def test_tenant_a_bundle_never_lands_in_tenant_b(tmp_path):
    sb = BizStore(tmp_path / 'tenant-b' / 'db', 'tenant-b')
    try:
        before = _activity(sb)
        for dry in (True, False):
            with pytest.raises(importer.ImportRefused) as e:
                importer.run(sb, bundle(), dry_run=dry, expect_tenant='tenant-a')
            assert e.value.code == 'tenant_mismatch'
        assert _activity(sb) == before and sb.collection_counts() == {}
    finally:
        sb.close()
    # a dry run pointed at B's db dir while claiming to be A is refused by the copy's own meta.tenant
    with pytest.raises(importer.ImportRefused) as e:
        importer.run_dry_at(tmp_path / 'tenant-b' / 'db', 'tenant-a', bundle())
    assert e.value.code == 'tenant_mismatch'


# ── a dry run is write-free: every byte of the live db dir is unchanged ───────
def _fingerprint(d):
    # The measuring process must not close any descriptor in the SQLite owner.
    return json.loads(subprocess.check_output([sys.executable, '-c', """
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1])
print(json.dumps({str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in root.rglob('*') if p.is_file()}))
""", str(d)], timeout=30))


def test_dry_run_with_the_store_open_changes_no_byte(store):
    importer.run(store, bundle(), dry_run=False, expect_tenant='tenant-a')   # a WAL with real content
    store.add_custom_schema({'collection': 'contact', 'fields': {'x_probe': {'type': 'string'}}}, by='owner')
    # Establish the current WAL read mark before comparing every byte, including the index.
    counts = store.collection_counts()
    before = _fingerprint(store.db_dir)
    assert {'business.db', 'business.db-wal', 'business.db-shm'} <= set(before)
    rep = importer.run(store, bundle(), dry_run=True, expect_tenant='tenant-a')
    assert rep['dry_run'] is True and _fingerprint(store.db_dir) == before
    assert rep['counts_before'] == counts == store.collection_counts()


def test_dry_run_on_a_closed_db_changes_no_byte_and_the_check_can_see_a_write(tmp_path):
    db = tmp_path / 'tenant-a' / 'db'
    s = BizStore(db, 'tenant-a')
    importer.run(s, bundle(), dry_run=False, expect_tenant='tenant-a')
    # leave the WAL un-checkpointed, as a container that was stopped leaves it: copy the files aside
    live = tmp_path / 'live'
    live.mkdir()
    for n in os.listdir(db):
        if os.path.isfile(db / n):
            (live / n).write_bytes((db / n).read_bytes())
    s.close()
    before = _fingerprint(live)
    assert 'business.db-wal' in before
    rep = importer.run_dry_at(live, 'tenant-a', bundle())
    assert _fingerprint(live) == before
    assert sum(v['already_imported'] for v in rep['collections'].values()) > 0   # it read the WAL content
    assert sum(v['created'] for v in rep['collections'].values()) == 0
    # control: the instrument sees a write. Opening the store (what the old dry run did) and closing
    # it checkpoints the WAL and changes the files.
    BizStore(live, 'tenant-a').close()
    assert _fingerprint(live) != before


def test_cli_dry_run_never_opens_the_live_db(tmp_path, monkeypatch, capsys):
    db = tmp_path / 'tenant-a' / 'db'
    s = BizStore(db, 'tenant-a')
    s.create('person', {'name': 'Already Here'}, by='owner')
    live = tmp_path / 'live'
    live.mkdir()
    for n in os.listdir(db):
        if os.path.isfile(db / n):
            (live / n).write_bytes((db / n).read_bytes())
    s.close()
    before = _fingerprint(live)
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    monkeypatch.setenv('BIZ_DB_DIR', str(live))
    monkeypatch.setattr('sys.stdin', __import__('io').StringIO(json.dumps({'sources': bundle()})))
    assert importer.main(['--expect-tenant', 'tenant-a']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['dry_run'] is True and out['counts_before']['person']['total'] == 1
    assert _fingerprint(live) == before


# ── the route ────────────────────────────────────────────────────────────────
@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', 'agent-key-tenant-a')
    monkeypatch.setenv('JAMBOT_TENANT', 'tenant-a')
    monkeypatch.setenv('BIZ_DB_DIR', str(tmp_path / 'clients' / 'tenant-a' / 'db'))
    monkeypatch.delenv('OVUI_DB_PATH', raising=False)
    monkeypatch.delenv('CANVAS_REQUIRE_AUTH', raising=False)
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    from app import create_app
    from routes.biz import biz_bp, jb_sdk_bp
    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    app.register_blueprint(biz_bp)
    app.register_blueprint(jb_sdk_bp)
    import services.auth as auth
    monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok')
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: 'user_owner_a')
    yield app.test_client()
    for s in list(app.extensions.get('biz', {}).values()):
        if hasattr(s, 'close'):
            s.close()


def test_route_refuses_a_bad_mapping_with_every_problem_and_dry_runs_a_good_one(client):
    m = copy.deepcopy(MAPPING)
    m['stores'][3]['collection'] = 'nope'
    m['stores'][0]['fields']['x_nope'] = 'a'
    r = client.post('/api/biz/v1/import', json={'sources': bundle(m)})
    assert r.status_code == 409 and r.get_json()['code'] == 'mapping_invalid'
    where = ' '.join(p['where'] for p in r.get_json()['problems'])
    assert 'shop-estimates).collection' in where and 'fields.x_nope' in where
    r = client.post('/api/biz/v1/import', json={'sources': bundle()})
    body = r.get_json()
    assert r.status_code == 200 and body['dry_run'] is True
    assert {s['entry']: s['created'] for s in body['canvas_data']['stores']}['shop-intakes'] == 1
    assert client.get('/api/biz/v1/contact').get_json()['records'] == []


# ── the rule language: whole row, file-level values, opening balances, units, single objects ──
def test_rule_language_features(store):
    stores = {
        D + 'bins.json': {'meta': {'countedAt': '2026-08-29T21:45:45Z', 'site': 'Yard'},
                          'products': [{'id': 'b1', 'label': 'R-38', 'bags': 4}, {'id': 'b2', 'label': 'R-49', 'bags': 0}],
                          'log': [{'id': 'm1', 'productId': 'b1', 'qty': -1}, {'id': 'm2', 'productId': 'b1', 'qty': 3}]},
        D + 'visits.json': [{'id': 'v1', 'date': '2026-08-28', 'hours': 1.5, 'strokes': 8900, 'binId': 'b2'}],
        D + 'draft.json': {'jobName': 'Shed', 'lines': [{'id': 1, 'sqft': '3456'}], 'nextId': 2},
    }
    mapping = {
        'format': 'jambot-canvas-data-mapping/1',
        'stores': [
            {'store': 'bins', 'items': 'products', 'collection': 'product',
             'fields': {'name': {'template': 'Bag {label}'}, 'r_value': {'path': 'label', 'transform': ['digits', 'num']},
                        'notes': {'path': '$file.meta.site'}}},
            # the opening count: on hand (4) less what the log moved (-1 + 3) = 2; never the raw 4
            {'store': 'bins', 'items': 'products', 'collection': 'stock_move', 'name': 'bins.opening',
             'fields': {'product_id': {'ref': 'bins.products', 'path': 'id'}, 'type': {'const': 'count'},
                        'qty': {'path': 'bags', 'less_sum_of': {'store': 'bins', 'items': 'log', 'path': 'qty',
                                                                'match': 'productId'}},
                        'date': '$file.meta.countedAt'}},
            {'store': 'visits', 'collection': 'event',
             'fields': {'title': {'const': 'Visit'}, 'date': 'date',
                        'duration_min': {'path': 'hours', 'scale': 60},
                        'notes': {'template': 'sets {strokes}'}}},
            {'store': 'draft', 'single': True, 'collection': 'estimate', 'id': {'const': 'draft'},
             'fields': {'title': 'jobName', 'lines': 'lines',
                        'pricing_inputs': {'object': {'whole-row': '@', 'next': 'nextId'}}}},
        ]}
    rep = importer.run(store, bundle(mapping, stores), dry_run=False, expect_tenant='tenant-a')
    prods = {p['data']['name']: p for p in _rows(store, 'product')}
    assert prods['Bag R-38']['data']['r_value'] == 38 and prods['Bag R-38']['data']['notes'] == 'Yard'
    opening = {m['data']['product_id']: m['data'] for m in _rows(store, 'stock_move')}
    assert opening[prods['Bag R-38']['id']]['qty'] == 2 and opening[prods['Bag R-49']['id']]['qty'] == 0
    assert opening[prods['Bag R-38']['id']]['date'] == '2026-08-29'
    ev = _rows(store, 'event')[0]['data']
    assert ev['duration_min'] == 90 and ev['notes'] == 'sets 8900'
    est = _rows(store, 'estimate')[0]['data']
    assert est['pricing_inputs']['whole-row'] == stores[D + 'draft.json'] and est['pricing_inputs']['next'] == 2
    assert _by_store(rep)['draft']['rows_in_file'] == 'object'
    # the single object's id is a constant: an edited draft is the same record, not a new one
    stores[D + 'draft.json']['jobName'] = 'Shed v2'
    rep2 = importer.run(store, bundle(mapping, stores), dry_run=False, expect_tenant='tenant-a')
    assert _by_store(rep2)['draft']['already_imported'] == 1 and len(_rows(store, 'estimate')) == 1


# ── the card-number check and identifiers (host ruling 2026-12-03) ───────────────────────────────────
# A legacy row id made by a page from Date.now() plus a random suffix: its 14-digit run passes Luhn.
LUHN_ID = '17880399515242c2b'
LUHN_RUN = '17880399515242'


def _inv(log_rows, log_fields=None, unmapped_to=None):
    stores = {D + 'bins.json': {'products': [{'id': 'p30', 'r': 30}], 'log': log_rows}}
    fields = {'product_id': {'ref': 'bins.products', 'path': 'productId'}, 'qty': 'qty',
              'type': {'const': 'correction'}, 'date': 'at', 'reason': {'path': 'note', 'default': 'Adjustment'},
              'x_legacy': '@', 'x_legacy_id': {'path': 'id', 'transform': 'str'}}
    fields.update(log_fields or {})
    fields = {k: v for k, v in fields.items() if v is not None}       # None drops a rule (e.g. the "@" copy)
    log = {'store': 'bins', 'items': 'log', 'collection': 'stock_move', 'fields': fields}
    if unmapped_to:
        log['unmapped_to'] = unmapped_to
    mapping = {'format': importer_canvas.MAPPING_FORMAT, 'stores': [
        {'store': 'bins', 'items': 'products', 'collection': 'product', 'fields': {'name': {'template': 'R-{r}'}}},
        log]}
    return bundle(mapping, stores)


def _inv_schema(s):
    s.add_custom_schema({'collection': 'stock_move', 'fields': {
        'x_legacy': {'type': 'object'}, 'x_legacy_id': {'type': 'string'}, 'x_ref': {'type': 'string'},
        'x_notes': {'type': 'text'}, 'x_leftovers': {'type': 'text'}}}, by='owner')


def _row(rid=LUHN_ID, **kw):
    return {'id': rid, 'productId': 'p30', 'qty': -1, 'note': 'Quick remove', 'at': '2026-08-29T21:45:51.524Z', **kw}


def test_card_fixture_is_card_like():
    # without this the tests below prove nothing: the id really does trip the check on its own
    from services.biz.schema import contains_card_number
    assert contains_card_number(LUHN_ID) and contains_card_number(LUHN_RUN)
    assert contains_card_number({'note': 'paid ' + LUHN_RUN})


def test_a_luhn_looking_source_id_in_the_id_field_imports(store):
    _inv_schema(store)
    rows = [_row(), _row(rid=LUHN_RUN, qty=2, note='Delivered')]      # suffixed and bare Date.now() ids
    rep = importer.run(store, _inv(rows), dry_run=False, expect_tenant='tenant-a')
    assert rep['rejects'] == [] and _by_store(rep)['bins.log']['created'] == 2
    moves = {m['data']['x_legacy_id']: m['data'] for m in _rows(store, 'stock_move')}
    assert set(moves) == {LUHN_ID, LUHN_RUN}
    assert moves[LUHN_ID]['x_legacy']['id'] == LUHN_ID and moves[LUHN_ID]['reason'] == 'Quick remove'
    # a field the mapping explicitly types as an id is an identifier too (and so is its key in the "@" copy)
    store2 = BizStore(store.db_dir.parent.parent / 'tenant-b' / 'db', 'tenant-b')
    try:
        _inv_schema(store2)
        rep2 = importer.run(store2, _inv([_row(rid='L1', legacyRef=LUHN_RUN)],
                                         {'x_ref': {'path': 'legacyRef', 'is_id': True}}),
                            dry_run=False, expect_tenant='tenant-b')
        assert rep2['rejects'] == []
        d = _rows(store2, 'stock_move')[0]['data']
        assert d['x_ref'] == LUHN_RUN and d['x_legacy']['legacyRef'] == LUHN_RUN
    finally:
        store2.close()


NO_COPY = {'x_legacy': None}        # each case below isolates ONE place; the "@" copy has its own case


@pytest.mark.parametrize('row, extra_fields, unmapped_to', [
    (_row(note='card ' + LUHN_RUN), NO_COPY, None),                              # a note -> reason (string)
    (_row(note=LUHN_ID), NO_COPY, None),                                         # the id's exact text, in a note
    (_row(memo='card ' + LUHN_RUN), {**NO_COPY, 'x_notes': 'memo'}, None),       # a text field
    (_row(memo=LUHN_ID), {**NO_COPY, 'x_notes': 'memo'}, None),                  # the id's exact text, in text
    (_row(memo=LUHN_RUN), NO_COPY, 'x_leftovers'),                               # an unmapped field kept as text
    (_row(memo=LUHN_RUN), None, None),                                           # another key of the "@" copy
    (_row(legacyRef=LUHN_ID), {**NO_COPY, 'x_ref': 'legacyRef'}, None),          # a string field NOT typed as id
    (_row(legacyRef=LUHN_RUN, note='card ' + LUHN_RUN),                          # an is_id field does not open
     {**NO_COPY, 'x_ref': {'path': 'legacyRef', 'is_id': True}}, None),          # the note next to it
])
def test_the_same_digits_outside_the_id_are_still_refused(store, row, extra_fields, unmapped_to):
    _inv_schema(store)
    rep = importer.run(store, _inv([row], extra_fields, unmapped_to), dry_run=False, expect_tenant='tenant-a')
    assert [r['code'] for r in rep['rejects']] == ['card_number_refused']
    assert _rows(store, 'stock_move') == []


@pytest.mark.parametrize('rule, needle', [
    ({'path': 'note', 'is_id': True}, 'only a string field'),                   # x_notes is a text field
    ({'object': {'k': {'path': 'id', 'is_id': True}}}, 'never a part of one'),  # inside an object
    ({'path': 'legacyRef', 'is_id': 'yes'}, 'must be true'),
])
def test_is_id_only_types_a_whole_string_field(store, rule, needle):
    _inv_schema(store)
    field = 'x_legacy' if 'object' in rule else 'x_ref' if rule.get('is_id') == 'yes' else 'x_notes'
    b = _inv([_row()], {field: rule})
    problems = importer_canvas.validate_mapping(b[MAP], store.registry)
    assert any(needle in p['problem'] for p in problems), problems

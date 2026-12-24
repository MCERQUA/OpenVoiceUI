"""The app list behind "Search 360 apps": its shape, what must never be in it, and its two actions.

The list is public and read by every account, so the checks are on the file itself; `ready` entries
must pass the same allowlist a shared recipe passes. The route tests need Flask and are skipped
without it; the network is faked as in test_custom_connectors.py. Names and keys are made up.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'tests')]

from services import app_directory as directory  # noqa: E402
from services import connector_recipes as recipes  # noqa: E402
from services import custom_connectors as cc  # noqa: E402

TEXT = directory.DIRECTORY_PATH.read_text(encoding='utf-8')
DATA = json.loads(TEXT)
APPS = DATA['apps']
READY = [a for a in APPS if a['state'] == 'ready']
_ALWAYS = {'id', 'name', 'cat', 'does', 'state', 'sites'}
_MAY = {'also', 'rows', 'note', 'steps', 'link', 'read', 'connect'}
_STATES = {'ready', 'try', 'signin', 'shared', 'no', 'unchecked'}


def test_shape_size_and_count():
    assert len(TEXT.encode()) < 200_000
    assert len(APPS) >= 360                     # the search field says 360
    assert set(DATA) == {'version', 'updated', 'often', 'words', 'apps'}
    ids = [a['id'] for a in APPS]
    assert len(set(ids)) == len(ids) and set(DATA['often']) <= set(ids)
    for a in APPS:
        assert _ALWAYS <= set(a) <= _ALWAYS | _MAY, a['id']
        assert a['state'] in _STATES and re.fullmatch(r'[a-z0-9_]{1,40}', a['id']) and a['cat'] in DATA['words'], a['id']
        assert re.match(r'Your agent (can|cannot) ', a['does']) and '\n' not in a['does'] and len(a['does']) <= 200, a['id']
        assert bool(a.get('steps')) == (a['state'] in ('ready', 'try')) == bool(a.get('link')) == bool(a.get('read')), a['id']
        assert ('connect' in a) == (a['state'] == 'ready'), a['id']
        assert a['state'] != 'no' or a['note'] and a['does'].startswith('Your agent cannot '), a['id']      # nothing is promised


def test_every_link_is_https_on_the_vendors_own_domain():
    assert any('link' in a for a in APPS)
    for a in APPS:
        urls = re.findall(r'[a-z]+://[^\s"\\]+', json.dumps(a))
        assert urls == ([a['link']] if 'link' in a else []), a['id']
        for url in urls:
            p = urlparse(url)
            assert p.scheme == 'https' and p.netloc == p.hostname, a['id']
            sites = a['sites'] + [d for d, app_domain in recipes._ALSO_AT.items() if app_domain in a['sites']]
            assert any(recipes.vendor_domain(p.hostname) == recipes.vendor_domain(s) for s in sites), (a['id'], url)


def test_nothing_about_clients_or_about_us_is_in_it():
    for word in ('client_tenants', 'tenant', 'listed_in', '"quote"', '"verdict"', '"facts"', 'jam-bot', 'jambot',
                 '/home/', '/mnt/', 'data/connectors', 'app-catalog', 'skill ', 'localhost', '.internal', '@', 'our client', 'clients use'):
        assert word not in TEXT.lower(), word
    assert not re.search(r'\b(?:10|127|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+', TEXT)
    assert not re.search(r'[\U0001F000-\U0001FAFF\u2600-\u27BF]', TEXT)


def test_every_ready_app_passes_the_draft_and_the_recipe_check():
    assert READY
    for a in READY:
        body, listed = directory.draft(a)
        why = body.pop('why')
        assert len(why) <= 200 and listed['steps'] == a['steps']
        definition = cc.normalize_definition(body)
        assert all(x['method'] == 'GET' and x['access'] == 'read' for x in definition['actions']), a['id']
        recipe = recipes.build(definition, ['acme'], ['k' * 20])
        assert recipe['scope'] == 'shared', (a['id'], recipe.get('reason'))
        assert not recipes.problem(recipe), a['id']
        assert [x['name'] for x in recipe['actions']] == [x['name'] for x in definition['actions']], a['id']
        assert cc._card({'definition': definition})['docs_elsewhere'] is False, a['id']
        assert directory.app_for(definition)['id'] == a['id']


def test_the_words_added_for_listed_apps_still_refuse_names():
    stripe = next(a for a in READY if a['id'] == 'stripe')
    body, _ = directory.draft(stripe)
    body.pop('why')
    for path in ('/v1/users/janedoe', '/v1/janedoe/invoices', '/v1/repos/acmecorp', '/v1/accounts/forms-of-acme', '/v1/accounts/house'):
        bad = cc.normalize_definition({**body, 'actions': [{**body['actions'][0], 'path': path}]})
        assert recipes.build(bad, [], [])['scope'] == 'private', path
    assert not recipes.docs_belong('developers.hubspot.com.evil.example', 'hubapi.com')
    assert not recipes.docs_belong('docs.hubspot.com', 'stripe.com')


def test_app_for_a_host_by_domain_and_name():
    assert directory.app_for({'host': 'api.stripe.com', 'name': 'Anything'})['id'] == 'stripe'
    assert directory.app_for({'host': 'www.googleapis.com', 'name': 'Gmail'}) is None
    assert directory.app_for({'host': 'mail.google.com', 'name': 'Gmail'})['id'] == 'gmail'
    assert directory.app_for({'host': 'mail.google.com', 'name': 'Pat Example'}) is None
    assert directory.app_for({'host': 'files.owner-own.example', 'name': 'Stripe'}) is None


def test_no_link_opens_as_raw_text():
    for a in APPS:
        assert not a.get('link', '').rstrip('/').lower().endswith(('.md', '.txt', 'llms')), (a['id'], a['link'])


def test_a_wrong_key_code_counts_only_for_that_apps_own_test():
    """Cloudflare answers a short wrong key with 400. Said of its hand-checked test call and of nothing else."""
    def verdict(app_id, status, **changes):
        body, _ = directory.draft(next(a for a in READY if a['id'] == app_id))
        body.pop('why')
        definition = cc.normalize_definition({**body, **changes})
        return cc.run_test(definition, 'k' * 20, http_override=lambda *a, **kw: (status, {}))['verdict']

    assert verdict('cloudflare', 400) == cc.FAIL
    assert verdict('cloudflare', 500) == cc.CANNOT_TELL
    assert verdict('stripe', 400) == cc.CANNOT_TELL
    assert verdict('cloudflare', 400, test={'path': '/client/v4/zones'}) == cc.CANNOT_TELL


# ---------------------------------------------------------------------------
# What an account has saved (no Flask needed)
# ---------------------------------------------------------------------------

TENANT = 'tenant-alpha'


@pytest.fixture()
def account(tmp_path, monkeypatch):
    from services import vault
    monkeypatch.setattr(vault, '_CLIENTS_DIR', tmp_path / 'clients')
    monkeypatch.setattr(vault, '_RUNTIME_VAULT_DIR', tmp_path / 'nowhere')
    monkeypatch.setattr(cc, '_notify', lambda *a: None)
    vault.ensure_vault(TENANT)
    return tmp_path / 'clients' / TENANT / 'vault' / directory.WISHES_FILENAME


def _listed_stripe():
    return directory.draft(next(a for a in READY if a['id'] == 'stripe'))


def _own_stripe(**changes):
    """A draft an agent made for the same address, under its own name."""
    body, _ = _listed_stripe()
    return {**body, 'name': 'Stripe billing', 'actions': body['actions'][:1], **changes}


def _confirmed(cid):
    """As if the owner had entered a key that worked."""
    records = cc._read(TENANT)
    records[cid].update(confirmed_at='2026-12-01T00:00:00Z', share=True)
    cc._write(TENANT, records)


@pytest.mark.parametrize('bad', ['not json', '{"version": 1}', '{"wishes": {}}',
                                 '{"wishes": [{"app": "jobber", "date": "2026-12-01", "kind": "other"}]}'])
def test_an_unreadable_or_odd_wish_file_is_never_written_over(account, bad):
    account.write_text(bad)
    with pytest.raises((ValueError, KeyError)):
        directory.add_wish(TENANT, 'quickbooks')
    assert account.read_text() == bad


def test_a_note_that_cannot_be_written_does_not_stop_the_owner(account):
    account.write_text('not json')
    directory.note_worked(TENANT, {'host': 'api.stripe.com', 'name': 'Stripe'})      # no exception
    assert account.read_text() == 'not json'


def test_two_wishes_at_the_same_moment_are_both_kept(account, monkeypatch):
    real = directory.wishes

    def slow(tenant):
        found = real(tenant)
        time.sleep(0.2)          # long enough for the other one to read the same, were there no lock
        return found

    monkeypatch.setattr(directory, 'wishes', slow)
    both = [threading.Thread(target=directory.add_wish, args=(TENANT, a)) for a in ('jobber', 'quickbooks')]
    for t in both:
        t.start()
    for t in both:
        t.join(5)
    assert sorted(w['app'] for w in json.loads(account.read_text())['wishes']) == ['jobber', 'quickbooks']


def test_an_app_that_is_connected_already_gets_no_second_draft_from_the_list(account):
    cid = cc.save_draft(TENANT, _own_stripe())['id']
    _confirmed(cid)
    body, listed = _listed_stripe()
    assert cc.save_draft(TENANT, body, listed=listed) == {'id': cid, 'state': 'unchanged'}
    assert list(cc._read(TENANT)) == [cid]


@pytest.mark.parametrize('how', ['remove', 'say_no'])
def test_dropping_a_draft_leaves_the_note_of_the_one_that_worked(account, how):
    def drop(cid):
        if how == 'remove':
            cc.remove(TENANT, cid)
        else:
            with cc._locked(TENANT):
                cc._say_no_locked(TENANT, cc._read(TENANT), [cid])

    first = cc.save_draft(TENANT, _own_stripe())['id']
    _confirmed(first)
    directory.note_worked(TENANT, cc._read(TENANT)[first]['definition'])
    second = cc.save_draft(TENANT, _own_stripe(name='Stripe two'))['id']
    assert second != first
    drop(second)                 # never confirmed: it never worked, so it takes nothing back
    assert [w['kind'] for w in directory.wishes(TENANT)] == ['worked']
    drop(first)                  # the one that did
    assert directory.wishes(TENANT) == []


# ---------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------

try:
    import flask  # noqa: F401
    from test_custom_connectors import AGENT_KEY, KEY, env  # noqa: F401
    from routes import app_directory as routes
except ImportError:                                 # no Flask here: the file checks above still run
    routes = None
needs_flask = pytest.mark.skipif(routes is None, reason='Flask is not installed')


@pytest.fixture()
def apps(env):  # noqa: F811
    env.http.application.register_blueprint(routes.app_directory_bp)
    env.accepted = [KEY]
    env.wish_file = env.vault / 'connector-wishes.json'
    env.wishes = lambda: [(w['app'], w['kind']) for w in json.loads(env.wish_file.read_text())['wishes']] if env.wish_file.exists() else []
    return env


@needs_flask
def test_the_list_is_served_with_what_was_asked_for(apps):
    got = apps.owner('GET', '/api/vault/apps').get_json()
    assert got['wished'] == [] and len(got['apps']) == len(APPS)
    assert apps.owner('POST', '/api/vault/apps/jobber/wish').status_code == 200
    assert apps.owner('GET', '/api/vault/apps').get_json()['wished'] == ['jobber']


@needs_flask
def test_a_wish_is_the_app_the_date_and_nothing_else(apps):
    for _ in range(2):
        assert apps.owner('POST', '/api/vault/apps/jobber/wish', json={'note': 'Pat', 'host': 'pat.example'}).status_code == 200
    saved = json.loads(apps.wish_file.read_text())
    assert set(saved) == {'version', 'wishes'} and len(saved['wishes']) == 1
    assert set(saved['wishes'][0]) == {'app', 'date', 'kind'} and saved['wishes'][0]['app'] == 'jobber'
    assert re.fullmatch(r'\d{4}-\d\d-\d\d', saved['wishes'][0]['date']) and saved['wishes'][0]['kind'] == 'wish'
    for other in ('stripe', 'twilio', 'no_such_app'):
        assert apps.owner('POST', f'/api/vault/apps/{other}/wish').status_code == 404, other
    assert apps.owner('POST', '/api/vault/apps/..%2Fjobber/wish').status_code in (400, 404, 405)
    apps.wish_file.write_text('not json')
    assert apps.owner('POST', '/api/vault/apps/quickbooks/wish').status_code == 503
    assert apps.wish_file.read_text() == 'not json'            # never written over


@needs_flask
@pytest.mark.parametrize('path', ['jobber/wish', 'stripe/start'])
def test_only_the_signed_in_owner_from_the_app_itself(apps, path):
    url = f'/api/vault/apps/{path}'
    good = {'Authorization': 'Bearer owner-session', 'Origin': 'http://localhost'}
    for headers in ({**good, 'X-Agent-Key': AGENT_KEY}, {'X-Agent-Key': AGENT_KEY}, {'Origin': 'http://localhost'},
                    {**good, 'Origin': 'https://elsewhere.example'}, {**good, 'Sec-Fetch-Site': 'cross-site'}):
        assert apps.http.post(url, headers=headers).status_code == 403, headers
    assert apps.http.post(url + '?tenant=other', headers=good).status_code == 403
    assert not apps.wish_file.exists() and apps.row('cx_stripe') is None
    # Control: without the check the agent would get through, so the refusals above are its doing.
    apps.monkeypatch.setattr(routes, 'owner_only', lambda: None)
    assert apps.http.post(url, headers={'X-Agent-Key': AGENT_KEY}).status_code == 200


@needs_flask
def test_set_up_from_the_list_then_the_usual_card_and_key(apps):
    for other in ('jobber', 'housecall_pro', 'no_such_app'):
        assert apps.owner('POST', f'/api/vault/apps/{other}/start').status_code == 404, other
    got = apps.owner('POST', '/api/vault/apps/stripe/start', json={'host': 'evil.example'}).get_json()
    assert got == {'ok': True, 'id': 'cx_stripe'}
    row = apps.row('cx_stripe')
    card = row['custom']['card']
    assert row['connected'] is False and card['host'] == 'api.stripe.com' and card['test']['path'] == '/v1/balance'
    assert card['listed']['app'] == 'stripe' and card['listed']['steps'] and card['moved_from'] == ''
    assert apps.sent == []                                     # nothing was called, and there is no key yet
    apps.confirm('cx_stripe')
    assert apps.row('cx_stripe')['connected'] is True
    assert apps.wishes() == [('stripe', 'worked')]
    assert KEY not in apps.wish_file.read_text() and 'api.stripe.com' not in apps.wish_file.read_text()
    # Connected already: opened, not made a second time.
    assert apps.owner('POST', '/api/vault/apps/stripe/start').get_json()['id'] == 'cx_stripe'
    assert [r['id'] for r in apps.owner('GET', '/api/vault/connectors').get_json()['connectors'] if r.get('custom')] == ['cx_stripe']
    # Taken back with the recipe, and with the connector.
    apps.owner('POST', '/api/vault/connectors/custom/cx_stripe/share', json={'share': False})
    assert apps.wishes() == []
    apps.owner('POST', '/api/vault/connectors/custom/cx_stripe/share', json={'share': True})
    assert apps.wishes() == [('stripe', 'worked')]
    apps.owner('POST', '/api/vault/connectors/custom/cx_stripe/remove')
    assert apps.wishes() == []


@needs_flask
def test_without_the_owners_yes_nothing_is_noted(apps):
    apps.owner('POST', '/api/vault/apps/stripe/start')
    apps.confirm('cx_stripe', share=False)
    assert apps.row('cx_stripe')['connected'] is True and apps.wishes() == []


@needs_flask
def test_an_agent_cannot_say_a_draft_is_from_the_list(apps):
    body, listed = directory.draft(next(a for a in READY if a['id'] == 'stripe'))
    r = apps.agent('POST', '/mcp/connectors/drafts', json={**body, 'listed': listed})
    assert r.status_code == 400
    apps.owner('POST', '/api/vault/apps/stripe/start')
    assert apps.row('cx_stripe')['custom']['card']['listed']
    apps.save({**body, 'host': 'api.stripe-pay.example'})      # the agent changes it: the mark goes, the move shows
    card = apps.row('cx_stripe')['custom']['card']
    assert card['listed'] is None and 'api.stripe.com' in card['moved_from']


@needs_flask
def test_nothing_is_set_up_where_no_key_can_be_entered(apps):
    apps.monkeypatch.setenv('VAULT_KEK_PATH', '')
    apps.monkeypatch.setattr('services.vault_crypto.DEFAULT_KEK_PATH', str(apps.tmp / 'absent'))
    assert apps.owner('POST', '/api/vault/apps/stripe/start').status_code == 503
    assert apps.row('cx_stripe') is None

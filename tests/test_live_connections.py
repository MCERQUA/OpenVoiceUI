"""Rows for connections an account already has (services/live_connections.py).

Fake checks and a fake clock only: nothing here touches a real vault or the network.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from flask import Flask

import routes.hub_connectors as hub
import services.live_connections as live
import services.vault as vault_svc
from routes.vault import vault_bp

START = datetime(2030, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
MANAGED_IDS = ('google_ads', 'ga4_gsc', 'social')


class Clock:
    def __init__(self):
        self.s = 0.0

    def __call__(self):
        return self.s

    def now(self):
        return START + timedelta(seconds=self.s)


def stamp(seconds=0):
    return (START + timedelta(seconds=seconds)).strftime('%Y-%m-%dT%H:%M:%SZ')


class Env:
    """One account: its app, what the three JamBot-run sources answer, and the server's tenant."""

    def __init__(self, tmp_path, monkeypatch):
        self.clock = Clock()
        monkeypatch.setattr(live, '_plugins', {})
        monkeypatch.setattr(live, '_records', {})
        monkeypatch.setattr(live, '_clock', self.clock)
        monkeypatch.setattr(live, '_utcnow', self.clock.now)
        monkeypatch.setattr(vault_svc, '_CLIENTS_DIR', tmp_path / 'clients')
        monkeypatch.setattr(vault_svc, '_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault')
        monkeypatch.setenv('VAULT_USERNAME', 'pilot')
        monkeypatch.delenv('DOMAIN', raising=False)
        for name in ('GITHUB', 'GOOGLE'):
            monkeypatch.setenv(f'{name}_OAUTH_CLIENT_ID', 'demo-id')
            monkeypatch.setenv(f'{name}_OAUTH_CLIENT_SECRET', 'demo-secret')
        monkeypatch.delenv('OAUTH_RELAY_URL', raising=False)
        self.tenant = 'alpha'
        self.answers = {('alpha', cid): {'status': 'not_connected'} for cid in MANAGED_IDS}
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True, CLERK_AUTH_ENABLED=False,
            HUB_CONNECTOR_TENANT_RESOLVER=lambda: self.tenant,
            HUB_CONNECTOR_PROVIDERS={cid: self._provider(cid) for cid in MANAGED_IDS})
        self.app.register_blueprint(vault_bp)
        self.app.register_blueprint(hub.hub_connectors_bp)
        self.client = self.app.test_client()

    def _provider(self, cid):
        def answer(tenant):
            result = self.answers.get((tenant, cid), {'status': 'not_connected'})
            if isinstance(result, Exception):
                raise result
            return result
        return answer

    def says(self, cid, when=None, tenant='alpha', **extra):
        state = {'status': 'connected', 'connected': True, 'account': 'acct-555-0199', **extra}
        if when is not None:
            state['checked_at'] = when
        self.answers[(tenant, cid)] = state

    def plugin(self, check, cid='housecall_pro', name='Housecall Pro', **meta):
        module = SimpleNamespace(connection_state=check)
        assert live.register_plugin('demo', {'id': cid, 'name': name, **meta}, [module])

    def rows(self, **request):
        response = self.client.get('/api/vault/connectors', **request)
        assert response.status_code == 200
        return {r['id']: r for r in response.get_json()['connectors']}

    def settle(self):
        for record in list(live._records.values()):
            if 'thread' in record:
                record['thread'].join(2)

    def load(self):
        """Open the list, let the checks finish, open it again."""
        self.rows()
        self.settle()
        return self.rows()


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


class Check:
    def __init__(self, answer=True):
        self.answer, self.calls = answer, 0

    def __call__(self):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def state_of(row):
    return row['live']['state'], row['live']['checked_at']


def test_connected_row_carries_the_time_of_the_check(env):
    env.plugin(Check(True), category='Accounting & Trades', description='Jobs and customers.')
    first = env.rows()['live_housecall_pro']
    assert (first['live']['state'], first['connected'], first['enabled']) == ('checking', False, False)
    env.settle()
    row = env.rows()['live_housecall_pro']
    assert row['live'] == {'state': 'connected', 'checked_at': stamp(), 'managed_by': ''}
    assert row['connected'] is True and row['enabled'] is True and row['platform_configured'] is True
    assert (row['name'], row['category'], row['unlocks'], row['account']) == (
        'Housecall Pro', 'Accounting & Trades', 'Jobs and customers.', '')


def test_false_is_not_listed(env):
    env.plugin(Check(False))
    assert 'live_housecall_pro' not in env.load()


@pytest.mark.parametrize('answer', [RuntimeError('secret-account@example.com'), 'yes', 1, None])
def test_no_clear_answer_is_could_not_check(env, caplog, answer):
    env.plugin(Check(answer))
    row = env.load()['live_housecall_pro']
    assert state_of(row) == ('unknown', '') and row['connected'] is False
    assert 'secret-account' not in caplog.text + json.dumps(row)


def test_slow_check_does_not_block_and_runs_once(env):
    release, calls = threading.Event(), []

    def slow():
        calls.append(1)
        release.wait(5)
        return True

    env.plugin(slow)
    begun = datetime.now()
    assert state_of(env.rows()['live_housecall_pro']) == ('checking', '')
    env.clock.s = live.CHECK_LIMIT_S - 1
    assert state_of(env.rows()['live_housecall_pro']) == ('checking', '')
    assert (datetime.now() - begun).total_seconds() < 2
    env.clock.s = live.CHECK_LIMIT_S + 1                     # past the time limit
    assert state_of(env.rows()['live_housecall_pro']) == ('unknown', '')
    env.clock.s = live.FRESH_S * 3
    env.rows()
    release.set()
    env.settle()
    assert len(calls) == 1                                    # one at a time
    assert state_of(env.rows()['live_housecall_pro']) == ('unknown', '')   # the late yes does not count


def test_old_result_is_shown_at_once_and_checked_again(env):
    check = Check(True)
    env.plugin(check)
    env.load()
    env.clock.s = live.FRESH_S - 1
    env.rows()
    env.settle()
    assert check.calls == 1
    env.clock.s = live.FRESH_S
    assert state_of(env.rows()['live_housecall_pro']) == ('connected', stamp())
    env.settle()
    assert check.calls == 2
    assert state_of(env.rows()['live_housecall_pro']) == ('connected', stamp(live.FRESH_S))


def test_a_days_old_answer_is_not_green(env):
    check = Check(True)
    env.plugin(check)
    env.says('google_ads', stamp())
    env.load()
    check.answer = False                                     # taken away while nobody looked
    env.clock.s = 3 * 86400
    answer = env.client.get('/api/vault/connectors').get_json()
    rows = {r['id']: r for r in answer['connectors']}
    for cid in ('live_housecall_pro', 'live_google_ads'):
        assert state_of(rows[cid]) == ('checking', stamp()) and rows[cid]['connected'] is False
    assert answer['live_checking'] is True
    env.settle()
    assert 'live_housecall_pro' not in env.rows()
    assert env.client.get('/api/vault/connectors').get_json()['live_checking'] is False


def test_no_thread_to_be_had_is_could_not_check(env, monkeypatch):
    check = Check(True)
    env.plugin(check)

    class NoThread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        m.setattr(live.threading, 'Thread', NoThread)
        assert state_of(env.rows()['live_housecall_pro']) == ('unknown', '')
    env.clock.s = live.FRESH_S
    env.rows()
    env.settle()
    assert state_of(env.rows()['live_housecall_pro']) == ('connected', stamp(live.FRESH_S))      # tried again


def test_failure_after_a_good_check_keeps_nothing_green(env):
    check = Check(True)
    env.plugin(check)
    env.load()
    check.answer = OSError('down')
    env.clock.s = live.FRESH_S
    env.load()
    row = env.rows()['live_housecall_pro']
    assert state_of(row) == ('unknown', stamp()) and row['connected'] is False and row['enabled'] is False


def test_not_connected_is_not_the_last_time_it_worked(env):
    check = Check(False)
    env.plugin(check)
    env.load()
    check.answer = OSError('down')
    env.clock.s = live.FRESH_S
    env.load()
    assert state_of(env.rows()['live_housecall_pro']) == ('unknown', '')


def test_the_accounts_own_sign_in_wins(env):
    env.plugin(Check(True), cid='github', name='GitHub')
    rows = env.load()
    assert 'github' not in rows and rows['live_github']['connected']      # replaces the offer to sign in
    token = vault_svc._vault_oauth_path('pilot', 'github')
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(json.dumps({'access_token': 'demo-token', 'connected_account': 'demo'}))
    rows = env.rows()
    assert rows['github']['connected'] and 'live_github' not in rows


def test_same_name_is_the_same_service(env):
    env.plugin(Check(True), cid='gh_plugin', name='github')
    rows = env.load()
    assert 'live_gh_plugin' in rows and 'github' not in rows


def test_only_a_proven_connection_takes_the_place_of_the_offer(env):
    check = Check(OSError('down'))
    env.plugin(check, cid='github', name='GitHub')
    assert 'github' in env.rows()                            # while it is checked
    assert 'github' in env.load()                            # and when that failed


@pytest.mark.parametrize('answer', [True, OSError('down')])
def test_a_connector_the_owner_made_is_never_pushed_out(env, answer):
    mine = {'id': 'cx_field_app', 'name': 'Field App', 'connected': False, 'custom': {'finished': False}}
    env.plugin(Check(answer), cid='field_app', name='Field App')
    with env.app.app_context():
        for _ in range(2):
            rows = [dict(mine)]
            live.add_rows(rows, env.app, None)
            assert mine in rows
            env.settle()


def test_an_uninstalled_plugin_is_gone(env):
    env.plugin(Check(True))
    env.load()
    live.forget_plugin('another')
    assert 'live_housecall_pro' in env.rows()
    live.forget_plugin('demo')
    assert 'live_housecall_pro' not in env.rows()


def test_a_proven_connection_does_not_vanish_when_its_source_gives_no_time(env):
    env.says('google_ads', stamp())
    assert env.load()['live_google_ads']['connected']
    env.says('google_ads')                                   # the next run is still going
    env.clock.s = live.FRESH_S
    env.load()
    assert state_of(env.rows()['live_google_ads']) == ('unknown', stamp())


def test_the_agent_hears_only_what_a_check_found_connected(env):
    check = Check(True)
    env.plugin(check)
    env.says('google_ads', stamp())
    assert live.set_up(env.app, 'alpha') == []                                 # not waited for, so not claimed
    env.settle()
    assert live.set_up(env.app, 'alpha') == ['google_ads', 'housecall_pro']    # nobody opened the list
    env.clock.s = live.FRESH_S
    live.set_up(env.app, 'alpha')
    env.settle()
    assert check.calls == 1                                                    # a talk looks once an hour, not more
    env.clock.s = live.SHOWN_S
    assert live.set_up(env.app, 'alpha') == ['google_ads', 'housecall_pro']
    env.settle()
    assert check.calls == 2


def test_the_agent_does_not_call_an_unconnected_plugin_connected(env):
    check = Check(False)
    env.plugin(check)
    for _ in range(2):
        assert live.set_up(env.app, 'alpha') == []
        env.settle()
    check.answer = ValueError('no way in')                                     # could not check: nothing is known
    env.clock.s = live.SHOWN_S
    live.set_up(env.app, 'alpha')
    env.settle()
    assert live.set_up(env.app, 'alpha') == [] and check.calls == 2


def test_what_was_connected_stays_named_until_a_check_says_no(env):
    check = Check(True)
    env.plugin(check)
    seen = []
    for n, answer in enumerate((True, ValueError('no way in'), False)):
        check.answer, env.clock.s = answer, n * live.SHOWN_S
        live.set_up(env.app, 'alpha')
        env.settle()
        seen.append(live.set_up(env.app, 'alpha'))
    assert seen == [['housecall_pro'], ['housecall_pro'], []]


def test_the_agent_of_another_account_hears_nothing_of_it(env):
    env.says('google_ads', stamp())
    for tenant in ('alpha', 'beta', None):
        live.set_up(env.app, tenant)
    env.settle()
    assert [live.set_up(env.app, t) for t in ('alpha', 'beta', None)] == [['google_ads'], [], []]


def test_the_page_is_told_to_look_again_while_only_our_own_sources_are_asked(env):
    env.says('google_ads', stamp())
    first = env.client.get('/api/vault/connectors').get_json()
    assert first['live_checking'] is True and not [r for r in first['connectors'] if 'live' in r]
    env.settle()
    second = env.client.get('/api/vault/connectors').get_json()
    assert second['live_checking'] is False and [r['id'] for r in second['connectors'] if 'live' in r] == ['live_google_ads']


def test_a_failed_collector_run_is_could_not_check(env):
    env.says('google_ads', check_failed=True)
    assert state_of(env.load()['live_google_ads']) == ('unknown', '')


def test_an_unverified_jambot_row_leaves_the_offer_to_sign_in(env, monkeypatch):
    monkeypatch.setitem(live.MANAGED, 'ga4_gsc', {**live.MANAGED['ga4_gsc'], 'name': 'GitHub'})      # an offer here
    env.says('ga4_gsc')                                      # named, no check behind it
    rows = env.load()
    assert 'github' in rows and 'live_ga4_gsc' not in rows
    env.says('ga4_gsc', stamp())
    env.clock.s = live.FRESH_S
    env.load()
    rows = env.rows()
    assert rows['live_ga4_gsc']['connected'] and 'github' not in rows


def test_jambot_run_rows(env):
    env.says('google_ads', stamp(-3600))
    rows = env.load()
    row = rows['live_google_ads']
    assert row['live'] == {'state': 'connected', 'checked_at': stamp(-3600), 'managed_by': 'JamBot'}
    assert 'live_social' not in rows and 'live_ga4_gsc' not in rows      # not connected: not listed
    assert 'acct-555-0199' not in json.dumps(rows)


@pytest.mark.parametrize('when, shown', [
    (None, ''),                                  # the source carries no time
    ('yesterday', ''),
    (stamp(86400), ''),                          # from the future
    (stamp(-7 * 86400), stamp(-7 * 86400)),      # too old to speak for today
])
def test_jambot_run_row_without_a_recent_check_is_not_green(env, when, shown):
    env.says('social', when)
    row = env.load().get('live_social')
    if not shown:                                # it never said when it looked: nothing to show
        assert row is None
    else:
        assert state_of(row) == ('unknown', shown) and row['connected'] is False


def test_jambot_source_that_fails(env):
    env.answers[('alpha', 'google_ads')] = {'status': 'unknown'}
    env.answers[('alpha', 'social')] = RuntimeError('down')
    assert not [i for i in env.load() if i.startswith('live_')]          # never seen: nothing to say
    env.says('google_ads', stamp())
    env.clock.s = live.FRESH_S
    env.load()
    env.answers[('alpha', 'google_ads')] = {'status': 'refused'}
    env.clock.s = live.FRESH_S * 2
    env.load()
    assert state_of(env.rows()['live_google_ads']) == ('unknown', stamp())


def test_the_tenant_comes_from_the_server_only(env):
    env.says('google_ads', stamp())
    env.says('social', stamp(), tenant='bravo')
    assert set(i for i in env.load() if i.startswith('live_')) == {'live_google_ads'}
    asked = env.rows(query_string={'tenant': 'bravo'}, headers={'X-Tenant': 'bravo'})
    assert 'live_social' not in asked and 'live_google_ads' in asked
    env.tenant = 'bravo'                       # another server identity in the same process
    assert 'live_google_ads' not in env.rows()
    env.settle()
    assert set(i for i in env.rows() if i.startswith('live_')) == {'live_social'}
    env.tenant = ''                            # unbound: none of the JamBot-run rows
    assert not [i for i in env.rows() if i.startswith('live_')]


@pytest.mark.parametrize('live_id', ['live_housecall_pro', 'live_google_ads'])
def test_no_write_route_takes_these_ids(env, tmp_path, live_id):
    env.plugin(Check(True))
    routes = [(rule.rule, method) for rule in env.app.url_map.iter_rules() if 'cred_id' in rule.arguments
              for method in rule.methods - {'HEAD', 'OPTIONS'}]
    assert len(routes) >= 10
    for rule, method in routes:
        response = env.client.open(rule.replace('<cred_id>', live_id), method=method,
                                   json={'enabled': True, 'value': 'x'})
        assert (response.status_code, response.get_json()['code']) == (404, 'read_only_connection'), (rule, method)
    assert not list(tmp_path.rglob('*.json'))


def test_a_broken_plugin_never_stops_the_start(env, tmp_path, monkeypatch):
    import services.plugins as plugins
    monkeypatch.setattr(plugins, 'PLUGIN_DIR', tmp_path / 'plugins')
    monkeypatch.setattr(plugins, '_registry', {})
    good = 'def connection_state():\n    return True\n'
    cases = {
        'a-missing': ({'id': 'one', 'name': 'One'}, ''),
        'b-not-callable': ({'id': 'two', 'name': 'Two'}, 'connection_state = True\n'),
        'c-not-a-dict': ('yes please', good),
        'd-bad-id': ({'id': '../x', 'name': 'X'}, good),
        'e-no-name': ({'id': 'five'}, good),
        'f-takes-a-jambot-id': ({'id': 'google_ads', 'name': 'Mine'}, good),
        'g-good': ({'id': 'seven', 'name': 'Seven'}, good),
        'h-same-id-again': ({'id': 'seven', 'name': 'Impostor'}, good),
    }
    for folder, (meta, code) in cases.items():
        home = tmp_path / 'plugins' / folder
        home.mkdir(parents=True)
        (home / 'r.py').write_text(f'from flask import Blueprint\nbp = Blueprint("{folder}", __name__)\n{code}')
        (home / 'plugin.json').write_text(json.dumps(
            {'id': folder, 'connection': meta, 'routes': [{'module': 'r.py', 'blueprint': 'bp'}]}))
    app = Flask(__name__)
    plugins.load_plugins(app)
    assert set(plugins._registry) == set(cases) and set(app.blueprints) == set(cases)
    assert list(live._plugins) == ['seven'] and live._plugins['seven'][0]['name'] == 'Seven'


def test_text_from_a_plugin_is_only_data(env):
    hostile = '<img src=x onerror=alert(1)> {{7*7}}'
    env.plugin(Check(True), name=hostile, description='d' * 5000, category=['no'], icon={'no': 1},
               managed_by='Someone Else', account='123456', connected=False)
    row = env.load()['live_housecall_pro']
    assert row['name'] == hostile and len(row['description']) == 300
    assert (row['category'], row['icon'], row['account']) == ('Connections', '', '')
    assert row['live']['managed_by'] == ''


# -- the check time each hub source carries ----------------------------------

def _platform(monkeypatch, body):
    monkeypatch.setattr(hub, '_platform_base', lambda: 'http://platform.invalid')
    monkeypatch.setattr(hub, '_platform_get', lambda base, path, tenant: (200, body))


@pytest.mark.parametrize('status, expected', [('ok', '2030-01-10T10:45:16Z'), ('failed', None)])
def test_ads_time_is_the_last_good_collector_run(monkeypatch, status, expected):
    _platform(monkeypatch, {'tenant': 'alpha', 'tables': [{'table': 'campaigns', 'rows_current': 4}],
                            'last_run': {'status': status, 'finished_at': '2030-01-10T10:45:16Z'}})
    state = hub._state_google_ads('alpha', None)
    assert state.get('checked_at') == expected and state.get('check_failed') is (None if expected else True)


@pytest.mark.parametrize('source, expected', [
    ('google-ops-broker', '2030-01-10T10:00:00Z'),
    ('google-ops-account-map', None),
    ('google-ops-broker+account-map', None),     # cannot tell which of the two said connected
])
def test_analytics_has_a_time_only_for_a_live_read(monkeypatch, source, expected):
    _platform(monkeypatch, {'tenant': 'alpha', 'connected': True, 'source': source, 'as_of': '2030-01-10T10:00:00Z'})
    assert hub._state_ga4_gsc('alpha', None).get('checked_at') == expected


def test_social_time_is_the_one_on_the_channel_slice(env, tmp_path, monkeypatch):
    monkeypatch.delenv('POSTIZ_OWNER_MAP', raising=False)
    monkeypatch.chdir(tmp_path)                                  # no owner map here
    as_of = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    slice_path = tmp_path / 'db' / 'feed-inbound' / 'social-channels.json'
    slice_path.parent.mkdir(parents=True)
    slice_path.write_text(json.dumps({'schema': 'feed-inbound/1', 'tenant': 'alpha', 'as_of': as_of,
                                      'read_at': as_of, 'channels': ['c1']}))
    env.app.config['BIZ_DB_DIR'] = str(tmp_path / 'db')
    with env.app.app_context():
        assert hub._state_social('alpha')['checked_at'] == as_of
        assert 'checked_at' not in hub._state_social('bravo')
        slice_path.write_text(json.dumps({'schema': 'feed-inbound/1', 'tenant': 'alpha', 'as_of': as_of, 'channels': ['c1']}))
        assert 'checked_at' not in hub._state_social('alpha')     # when it was copied is not when it was read
        from routes.biz import social_channels_checked_at
        assert social_channels_checked_at('bravo') == ''          # another account's slice gives no time

"""The verified owner (services/biz/verified_owner.py). Every number, id and business here is made up.

What must hold: only the operator's container env names the owner; anything missing or wrong is "not configured",
which is never yes; a number keeps its country code; an agent key cannot set or change it.
"""
import json
import logging
import re
from pathlib import Path

import pytest

from services.biz import verified_owner as vo
from services.biz.verified_owner import Answer, is_verified_owner, load, normalise_phone

ROOT = Path(__file__).resolve().parents[1]
TENANT = 'tenant-a'
PHONE = '+15550107777'
PHONE_2 = '+15550108888'
FOREIGN = '+5550107777'          # the same digits without the 1: another country, another person
LOGIN = 'user_owner_a'
LOGIN_2 = 'user_owner_b'


def _entry(**over):
    e = {'phones': ['+1 (555) 010-7777'], 'logins': [LOGIN], 'method': 'code_by_text',
         'verified_at': '2026-01-02T15:04:00Z', 'verified_by': 'operator one'}
    e.update(over)
    return {k: v for k, v in e.items() if v is not None}


def _record(*entries, tenant=TENANT):
    return json.dumps({'tenant': tenant, 'owners': list(entries) or [_entry()]})


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in (vo.ENV_NAME, 'BIZ_OWNER_USER_ID', 'BIZ_OWNER_CLERK_IDS', 'ALLOWED_USER_IDS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('JAMBOT_TENANT', TENANT)


@pytest.fixture
def owner(monkeypatch):
    def put(raw=None):
        monkeypatch.setenv(vo.ENV_NAME, _record() if raw is None else raw)
    return put


# ── the number ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize('raw, want', [
    ('+1 (555) 010-7777', PHONE),
    ('+15550107777', PHONE),
    ('1-555-010-7777', PHONE),
    ('555.010.7777', PHONE),
    ('(555) 010-7777', PHONE),
    ('  +1 555 010 7777 \n', PHONE),
    (FOREIGN, FOREIGN),
    ('+44 20 7946 0958', '+442079460958'),
    ('155-501', ''),                 # short code
    ('22395', ''),
    ('+12345678', ''),               # +1 is always eleven digits
    ('+555010777712345678', ''),     # longer than any number
    ('+0 555 010 7777', ''),
    ('0015550107777', ''),
    ('055 501 0777', ''),
    ('+1 555 010 7777 ext 2', ''),
    ('+15550107777,+15550108888', ''),
    ('+15550107777@example.com', ''),
    ('++15550107777', ''),
    ('', ''),
    (None, ''),
    (15550107777, ''),
])
def test_normalise_phone(raw, want):
    assert normalise_phone(raw) == want
    assert normalise_phone(want) == want            # a second pass changes nothing


def test_country_code_makes_two_different_numbers():
    assert normalise_phone(FOREIGN) != normalise_phone(PHONE)


# ── yes, no, not configured ─────────────────────────────────────────────────
def test_only_yes_is_true():
    assert bool(Answer.YES) is True
    assert bool(Answer.NO) is False
    assert bool(Answer.NOT_CONFIGURED) is False


def test_owner_by_phone_and_by_login(owner):
    owner()
    assert is_verified_owner('+1 555 010 7777') is Answer.YES
    assert is_verified_owner(f'clerk:{LOGIN}', kind='login', session='clerk') is Answer.YES
    assert is_verified_owner(PHONE_2) is Answer.NO
    assert is_verified_owner(f'clerk:{LOGIN_2}', kind='login', session='clerk') is Answer.NO


@pytest.mark.parametrize('sender', [
    FOREIGN,                     # differs only in the country code
    '5550107777',                # what a "+5550107777" looks like once another normaliser dropped its +
    '15550107777',               # no country code marker
    '(555) 010-7777',
    'agent:tenant-a', '', None, 'owner', '+1555010777', '+155501077770',
])
def test_these_senders_are_not_the_owner(owner, sender):
    owner()
    assert is_verified_owner(sender) is Answer.NO


@pytest.mark.parametrize('sender', [LOGIN, f'agent:{LOGIN}', f'staff:{LOGIN}', 'local:owner', 'clerk:', None,
                                    f'clerk:{LOGIN}x'])
def test_these_logins_are_not_the_owner(owner, sender):
    owner()
    assert is_verified_owner(sender, kind='login', session='clerk') is Answer.NO


def test_owner_with_a_foreign_number_is_not_matched_by_the_us_one(owner):
    owner(_record(_entry(phones=[FOREIGN])))
    assert is_verified_owner(FOREIGN) is Answer.YES
    assert is_verified_owner(PHONE) is Answer.NO


@pytest.mark.parametrize('raw', [None, '', '   '])
def test_missing_is_not_configured(monkeypatch, raw):
    if raw is not None:
        monkeypatch.setenv(vo.ENV_NAME, raw)
    for sender, kind in ((PHONE, 'phone'), (f'clerk:{LOGIN}', 'login')):
        assert is_verified_owner(sender, kind=kind, session='clerk') is Answer.NOT_CONFIGURED


def test_the_older_owner_settings_do_not_make_a_verified_owner(monkeypatch):
    monkeypatch.setenv('BIZ_OWNER_USER_ID', LOGIN)
    monkeypatch.setenv('BIZ_OWNER_CLERK_IDS', LOGIN)
    monkeypatch.setenv('ALLOWED_USER_IDS', LOGIN)
    assert is_verified_owner(f'clerk:{LOGIN}', kind='login', session='clerk') is Answer.NOT_CONFIGURED


def test_a_kind_the_record_does_not_name_is_not_configured(owner):
    owner(_record(_entry(logins=None)))
    assert is_verified_owner(f'clerk:{LOGIN}', kind='login', session='clerk') is Answer.NOT_CONFIGURED
    owner(_record(_entry(phones=None)))
    assert is_verified_owner(PHONE) is Answer.NOT_CONFIGURED


def test_an_unknown_kind_is_a_programming_error(owner):
    owner()
    with pytest.raises(ValueError):
        is_verified_owner(PHONE, kind='email')


def test_two_owners(owner):
    owner(_record(_entry(), _entry(phones=[PHONE_2], logins=[LOGIN_2], method='in_person',
                                   verified_by='operator two', verified_at='2026-02-03T10:00+02:00')))
    for sender in (PHONE, PHONE_2):
        assert is_verified_owner(sender) is Answer.YES
    for uid in (LOGIN, LOGIN_2):
        assert is_verified_owner(f'clerk:{uid}', kind='login', session='clerk') is Answer.YES
    assert is_verified_owner('+15550109999') is Answer.NO
    entries, why = load()
    assert why == 'ok' and [e['method'] for e in entries] == ['code_by_text', 'in_person']


# ── another business's record ───────────────────────────────────────────────
def test_another_business_record_is_not_configured(owner):
    owner(_record(tenant='tenant-b'))
    assert is_verified_owner(PHONE) is Answer.NOT_CONFIGURED


def test_no_tenant_in_the_container_is_not_configured(owner, monkeypatch):
    owner(_record(tenant=''))
    monkeypatch.delenv('JAMBOT_TENANT')
    assert is_verified_owner(PHONE) is Answer.NOT_CONFIGURED


# ── malformed ───────────────────────────────────────────────────────────────
MALFORMED = {
    'not json': '{"tenant": "tenant-a", "owners": [',
    'quoted twice': "'" + _record() + "'",
    'a list': json.dumps([_entry()]),
    'a bare number': PHONE,
    'no tenant': json.dumps({'owners': [_entry()]}),
    'extra top key': json.dumps({'tenant': TENANT, 'owners': [_entry()], 'also': 1}),
    'no owners': json.dumps({'tenant': TENANT, 'owners': []}),
    'owners not a list': json.dumps({'tenant': TENANT, 'owners': _entry()}),
    'entry not an object': json.dumps({'tenant': TENANT, 'owners': [PHONE]}),
    'unknown entry key': _record(_entry(phone=PHONE)),
    'phones not a list': _record(_entry(phones=PHONE)),
    'phone without +': _record(_entry(phones=['(555) 010-7777'])),
    'unreadable phone': _record(_entry(phones=['+1 555 010 7777 ext 2'])),
    'short code': _record(_entry(phones=['22395'])),
    'phone is a number': _record(_entry(phones=[15550107777])),
    'bad login': _record(_entry(logins=['owner@example.com'])),
    'agent as login': _record(_entry(logins=['agent:tenant-a'])),
    'nobody named': _record(_entry(phones=None, logins=None)),
    'no method': _record(_entry(method=None)),
    'unknown method': _record(_entry(method='agent_said_so')),
    'no time': _record(_entry(verified_at=None)),
    'no time zone': _record(_entry(verified_at='2026-01-02T15:04:00')),
    'impossible date': _record(_entry(verified_at='2026-13-45T15:04:00Z')),
    'nobody verified': _record(_entry(verified_by=None)),
    'blank verifier': _record(_entry(verified_by=' ')),
    'key written twice': _record().replace('"method":', '"method": "call_back", "method":'),
    'too long': _record(_entry(phones=['+1 555 010 7777'] * 400)),
    'deeply nested': '[' * 3999,
    'one good and one bad entry': _record(_entry(), _entry(method='x')),
}


@pytest.mark.parametrize('name', sorted(MALFORMED))
def test_malformed_is_not_configured_and_the_reason_holds_no_value(owner, name, caplog):
    owner(MALFORMED[name])
    with caplog.at_level(logging.ERROR, logger=vo.__name__):
        assert is_verified_owner(PHONE) is Answer.NOT_CONFIGURED
        assert is_verified_owner(f'clerk:{LOGIN}', kind='login', session='clerk') is Answer.NOT_CONFIGURED
        entries, why = load()
    assert entries is None and why
    said = why + ' '.join(r.getMessage() for r in caplog.records)
    assert not re.search(r'[0-9]{3}', said)              # no part of a number, however it was written
    for value in (LOGIN, 'example.com', 'operator one', 'agent_said_so'):
        assert value not in said


# ── an agent cannot set or change it ────────────────────────────────────────
def test_no_other_app_code_names_the_setting():
    """A route that wrote it by name would have to name it. Writers that take any name are tested below."""
    skip = {'tests', 'node_modules', '.git', 'runtime', 'venv', '.venv', '.home', '.extra'}
    hits = [str(p.relative_to(ROOT)) for p in ROOT.rglob('*.py')
            if not skip & set(p.relative_to(ROOT).parts) and vo.ENV_NAME in p.read_text(errors='replace')]
    assert sorted(hits) == ['services/biz/verified_owner.py', 'services/vault.py']      # the reader, and the writer that refuses it


AGENT_KEY = 'agent-key-made-up'
EVIL = _record(_entry(phones=['+15550109999'], logins=['user_intruder'], verified_by='agent'))


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The real app with sign-in ON, the vault, workspace and business routes, and every vault path in tmp."""
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_' + 'test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk')
    monkeypatch.setenv('AGENT_API_KEY', AGENT_KEY)
    monkeypatch.setenv('BIZ_DB_DIR', str(tmp_path / 'db'))
    monkeypatch.delenv('DOMAIN', raising=False)          # the vault then names the business from JAMBOT_TENANT
    monkeypatch.delenv('BIZ_SANDBOXES', raising=False)
    import services.auth as auth
    import services.vault as vault
    monkeypatch.setattr(auth, '_ADMIN_USER_IDS', {LOGIN})
    clients = tmp_path / 'clients'
    (clients / TENANT / 'compose').mkdir(parents=True)
    for name in ('.env', '.openclaw.env'):
        (clients / TENANT / 'compose' / name).write_text('# made up\n')
    platform = tmp_path / 'platform'
    platform.mkdir()
    (platform / 'platform-credentials.json').write_text(json.dumps({'version': 1, 'credentials': [
        {'id': 'demo', 'name': 'Demo', 'type': 'api_key', 'env_var': 'DEMO_KEY', 'consumers': {'openvoiceui': {}, 'openclaw': {}}},
        {'id': 'demo_two', 'name': 'Demo two', 'type': 'multi_field', 'consumers': {'openvoiceui': {}},
         'fields': [{'id': 'user', 'env_var': 'DEMO_USER'}, {'id': 'word', 'env_var': 'DEMO_WORD'}]},
        {'id': 'demo_owner', 'name': 'Demo owner', 'type': 'api_key', 'env_var': vo.ENV_NAME, 'consumers': {'openvoiceui': {}}},
        {'id': 'demo_file', 'name': 'Demo file', 'type': 'api_key'}]}))
    for attr, value in (('_CLIENTS_DIR', clients), ('_RUNTIME_VAULT_DIR', tmp_path / 'no-runtime-vault'),
                        ('_PLATFORM_CATALOG_PATH', platform / 'platform-credentials.json'),
                        ('_PLATFORM_OAUTH_PATH', platform / 'platform-oauth.json'),
                        ('_PLATFORM_OAUTH_ENV', platform / '.platform-oauth.env'),
                        ('_PLUGINS_DIR', tmp_path / 'no-plugins'), ('_catalog_cache', None)):
        monkeypatch.setattr(vault, attr, value)
    vault.ensure_vault(TENANT)
    from app import create_app
    from routes.biz import biz_bp
    from routes.vault import vault_bp
    from routes.workspace import workspace_bp
    application, _ = create_app(config_override={'TESTING': True})
    for bp in (vault_bp, workspace_bp, biz_bp):
        if bp.name not in application.blueprints:
            application.register_blueprint(bp)

    def as_user(uid):
        monkeypatch.setattr(auth, 'get_token_from_request', lambda: 'tok' if uid else None)
        monkeypatch.setattr(auth, 'verify_clerk_token', lambda t: uid)

    as_user(None)
    application.as_user = as_user
    application.clients = clients
    return application


BREAKS = ['\n', '\r', '\r\n', '\x0b', '\x0c', '\x1c', '\x85', '\u2028', '\u2029']


# One line, yet two settings to docker compose: what follows a closing quote is the next one.
SECOND_SETTING = [f'"x" {vo.ENV_NAME}=\'{EVIL}\'', f"'x' {vo.ENV_NAME}='{EVIL}'", f' \t"x"{vo.ENV_NAME}=1', f'"" {vo.ENV_NAME}=1']


def _writes():
    """Every write an account could aim at the setting: (method, path, body)."""
    cred = {'name': 'x', 'env_var': vo.ENV_NAME, 'value': EVIL}
    return [
        ('post', '/api/vault/credentials', cred),
        ('put', f'/api/vault/credentials/custom_{vo.ENV_NAME.lower()}', {'value': EVIL}),
        ('put', '/api/vault/credentials/demo_owner', {'value': EVIL}),
        *[('put', '/api/vault/credentials/demo', {'value': f'x{brk}{vo.ENV_NAME}={EVIL}'}) for brk in BREAKS],
        *[('put', '/api/vault/credentials/demo', {'value': v}) for v in SECOND_SETTING],
        ('put', '/api/vault/credentials/demo_two', {'fields': {'user': 'a', 'word': f'x\n{vo.ENV_NAME}={EVIL}'}}),
        ('post', '/api/vault/sync', {}),
        ('put', '/api/vault/platform-setup/google', {'client_id': f'x\n{vo.ENV_NAME}={EVIL}', 'client_secret': 'y'}),
        ('put', '/api/workspace/file', {'path': '.env', 'content': f'{vo.ENV_NAME}={EVIL}'}),
        ('post', '/api/admin/gateway/rpc', {'method': 'config.patch', 'params': {vo.ENV_NAME: EVIL}}),
        ('post', '/api/biz/v1/verified_owner', {'data': {vo.ENV_NAME: EVIL}}),
        ('put', '/api/biz/v1/verified-owner', {'value': EVIL}),
    ]


def _unchanged(app, before):
    import os
    assert os.environ.get(vo.ENV_NAME) == before
    for f in app.clients.rglob('*.env'):
        assert vo.ENV_NAME not in f.read_text()
    assert is_verified_owner('+15550109999') is not Answer.YES
    assert is_verified_owner('clerk:user_intruder', kind='login', session='clerk') is not Answer.YES


@pytest.mark.parametrize('before', [None, _record()], ids=['not yet set', 'already set'])
def test_the_agent_key_cannot_set_or_change_it(app, owner, before):
    if before:
        owner(before)
    client = app.test_client()
    for method, path, body in _writes():
        r = getattr(client, method)(path, json=body, headers={'X-Agent-Key': AGENT_KEY})
        assert r.status_code >= 400, (method, path, r.status_code)
        if path.startswith(('/api/vault/', '/api/workspace/', '/api/admin/')):
            assert r.status_code in (401, 403), (method, path, r.status_code)
        _unchanged(app, before)


@pytest.mark.parametrize('before', [None, _record()], ids=['not yet set', 'already set'])
def test_the_owners_own_sign_in_cannot_set_it_either(app, owner, before):
    """A page the agent wrote runs in the owner's browser with the owner's session, so that session must not
    be able to name the owner either."""
    if before:
        owner(before)
    app.as_user(LOGIN)
    client = app.test_client()
    statuses = [getattr(client, m)(p, json=b).status_code for m, p, b in _writes()]
    assert statuses[0] == 200        # the vault kept the text as a credential: it goes no further
    _unchanged(app, before)


@pytest.mark.parametrize('value', ['made=up #1', 'it"s fine\'s', '"one pair"', "'one pair'", 'a\\b', '{"json": "in one line"}'])
def test_an_ordinary_key_still_reaches_the_env_files(app, value):
    app.as_user(LOGIN)
    client = app.test_client()
    assert client.put('/api/vault/credentials/demo', json={'value': value}).status_code == 200
    for name in ('.env', '.openclaw.env'):
        assert f'DEMO_KEY={value}' in (app.clients / TENANT / 'compose' / name).read_text().splitlines()


@pytest.mark.parametrize('body', [{'value': 'one\ntwo'}, {'value': 'one\n'}, {'value': 'a\0b'},
                                  {'value': '"never closed'}, {'value': '"x\\"'}, {'value': '"a\\" B=1 "'}, {'value': SECOND_SETTING[0]}],
                         ids=['inside', 'at the end', 'nul', 'open quote', 'escaped end', 'escaped quote', 'second setting'])
def test_a_key_that_is_more_than_one_setting_is_refused_before_it_is_kept(app, body):
    import services.vault as vault
    app.as_user(LOGIN)
    client = app.test_client()
    r = client.put('/api/vault/credentials/demo', json=body)
    assert r.status_code == 400 and r.get_json()['saved'] is False and 'line break' in r.get_json()['message']
    assert 'demo' not in vault.read_vault(TENANT).get('credentials', {})
    assert client.put('/api/vault/credentials/demo_file', json=body).status_code == 200      # goes into no env file


@pytest.mark.parametrize('brk', BREAKS)
def test_the_env_writer_itself_refuses_a_second_line_and_the_operators_setting(tmp_path, brk):
    from services.vault import _update_env_file
    env = tmp_path / '.env'
    env.write_text('A=1\n')
    assert _update_env_file(env, {'A': f'2{brk}B=3', f'C{brk}D': '4', 'E=5': '6', vo.ENV_NAME: EVIL, f' {vo.ENV_NAME} ': EVIL,
                                  f'export {vo.ENV_NAME}': EVIL, 'H': SECOND_SETTING[0]}) is False
    assert env.read_text() == 'A=1\n'
    assert _update_env_file(env, {'A': f'2{brk}B=3', 'G': '7'}) is True                       # the good one is kept
    assert env.read_text().split() == ['A=1', 'G=7']


@pytest.mark.parametrize('session', ['staff', 'agent', '', None, 'Clerk'])
def test_a_login_counts_only_with_the_owners_own_session(owner, session):
    owner()
    assert is_verified_owner(f'clerk:{LOGIN}', kind='login', session=session) is Answer.NO
    assert is_verified_owner(f'clerk:{LOGIN}', kind='login') is Answer.NO


@pytest.mark.parametrize('raw', ['+1234567', '+4412345', '+15550107', '25550107777', '05550107777'])
def test_numbers_too_short_or_with_a_stray_first_digit_are_unreadable(raw):
    assert normalise_phone(raw) == ''


def test_files_and_records_the_agent_can_write_are_not_read(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ('verified_owner.json', '.env', vo.ENV_NAME):
        (tmp_path / name).write_text(EVIL)
    assert load() == (None, f'{vo.ENV_NAME} is not set')

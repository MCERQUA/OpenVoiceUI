"""The verified owner (services/biz/verified_owner.py). Every number, id and business here is made up.

What must hold: only the operator's read-only file names the owner; anything missing or wrong is "not configured",
which is never yes; a number keeps its country code; nothing the app or an agent can write is read.
"""
import json
import logging
import os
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
def _clean(monkeypatch, tmp_path):
    monkeypatch.setattr(vo, 'PATH', str(tmp_path / 'owner.json'))
    monkeypatch.setattr(vo, '_on_read_only_mount', lambda fd: True)      # the real one: see the mount tests
    for name in ('BIZ_OWNER_USER_ID', 'BIZ_OWNER_CLERK_IDS', 'ALLOWED_USER_IDS'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('JAMBOT_TENANT', TENANT)


@pytest.fixture
def owner():
    def put(raw=None):
        Path(vo.PATH).write_bytes(raw if isinstance(raw, bytes) else (_record() if raw is None else raw).encode())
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
def test_missing_or_empty_is_not_configured(owner, raw):
    if raw is not None:
        owner(raw)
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
    'not utf-8': _record().encode() + b'\xff',
    'too long, else good': _record() + ' ' * 4000,
    'deeply nested': '[' * 3999,
    'nested with an end': '[' * 1990 + ']' * 1990,
    'an entry that is a list': _record([]),
    'owners is a number': _record().replace('"owners": [', '"owners": 5, "x": ['),
    'owners is text': json.dumps({'tenant': TENANT, 'owners': 'abc'}),
    'owners is a count': json.dumps({'tenant': TENANT, 'owners': 5}),
    'phones is text': _record(_entry(phones=PHONE)),
    'logins is text': _record(_entry(logins=LOGIN)),
    'login with more after it': _record(_entry(logins=[LOGIN + '\nx'])),
    'time with more after it': _record(_entry(verified_at='2026-01-02T15:04:00Z x')),
    'name with more after it': _record(_entry(verified_by='operator one\nx')),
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


@pytest.mark.parametrize('session', ['staff', 'agent', '', None, 'Clerk'])
def test_a_login_counts_only_with_the_owners_own_session(owner, session):
    owner()
    assert is_verified_owner(f'clerk:{LOGIN}', kind='login', session=session) is Answer.NO
    assert is_verified_owner(f'clerk:{LOGIN}', kind='login') is Answer.NO


@pytest.mark.parametrize('raw', ['+1234567', '+4412345', '+15550107', '25550107777', '05550107777'])
def test_numbers_too_short_or_with_a_stray_first_digit_are_unreadable(raw):
    assert normalise_phone(raw) == ''


# ── nothing the app or an agent can write is read ───────────────────────────
REAL_PATH, REAL_CHECK = vo.PATH, vo._on_read_only_mount


def test_the_path_is_fixed_and_out_of_the_apps_own_folders():
    assert REAL_PATH == '/run/jambot-owner/owner.json'


def test_a_file_the_app_could_have_written_is_refused(owner, monkeypatch):
    owner()
    assert is_verified_owner(PHONE) is Answer.YES
    monkeypatch.setattr(vo, '_on_read_only_mount', REAL_CHECK)
    assert is_verified_owner(PHONE) is Answer.NOT_CONFIGURED
    assert load() == (None, 'the file is not on a read-only mount')


def test_the_mount_check_sees_a_read_only_mount():
    mounts = [line.split() for line in Path('/proc/self/mounts').read_text().splitlines()]
    for want in (True, False):
        for _dev, where, _kind, flags, *_ in mounts:
            if (flags.split(',')[0] == 'ro') is want and Path(where).is_dir() and os.access(where, os.R_OK):
                fd = os.open(where, os.O_RDONLY)
                try:
                    assert REAL_CHECK(fd) is want
                finally:
                    os.close(fd)
                break
        else:
            pytest.skip(f'no mount here that is {"read-only" if want else "writable"}')


def test_a_link_a_folder_and_a_pipe_are_refused(owner, tmp_path):
    owner()
    real = Path(vo.PATH)
    real.rename(tmp_path / 'elsewhere.json')
    real.symlink_to(tmp_path / 'elsewhere.json')
    assert load() == (None, 'the file cannot be opened')
    real.unlink()
    real.mkdir()
    assert load() == (None, 'it is not a file')
    real.rmdir()
    os.mkfifo(real)
    assert load() == (None, 'it is not a file')


def test_a_link_among_the_folders_is_refused(owner, tmp_path, monkeypatch):
    owner()
    (tmp_path / 'way').symlink_to(Path(vo.PATH).parent)
    monkeypatch.setattr(vo, 'PATH', str(tmp_path / 'way' / Path(vo.PATH).name))
    assert load() == (None, 'a folder of the path is a link')


def test_a_read_error_is_a_refusal_and_the_file_is_closed(owner, monkeypatch):
    owner()
    closed = []

    def broken(fd, n):
        raise OSError(5, 'made up')
    with monkeypatch.context() as m:
        close = os.close
        m.setattr(vo.os, 'read', broken)
        m.setattr(vo.os, 'close', lambda fd: (closed.append(fd), close(fd)))
        assert load() == (None, 'the file cannot be read')
    assert closed


def test_env_settings_and_files_the_agent_can_write_are_not_read(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ('verified_owner.json', '.env', 'BIZ_VERIFIED_OWNER'):
        (tmp_path / name).write_text(_record())
    for name in ('BIZ_VERIFIED_OWNER', 'VERIFIED_OWNER_PATH', 'BIZ_OWNER_FILE'):
        monkeypatch.setenv(name, _record())
    assert load() == (None, 'there is no owner record')


def test_no_other_app_code_names_the_file():
    skip = {'tests', 'node_modules', '.git', 'runtime', 'venv', '.venv', '.home', '.extra'}
    hits = [str(p.relative_to(ROOT)) for p in ROOT.rglob('*.py')
            if not skip & set(p.relative_to(ROOT).parts) and 'jambot-owner' in p.read_text(errors='replace')]
    assert hits == ['services/biz/verified_owner.py']

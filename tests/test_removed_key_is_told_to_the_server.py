"""
Removing a login where the app cannot reach the env files (a hosted container sees only the vault): the vault keeps a
mark with fingerprints and names, the host is asked, the owner is told, and only the host takes the mark off.
Every value here is made up; every path is under tmp_path.
"""
import hashlib
import json
import os

import pytest

import services.host_broker as host_broker
import services.vault as vault
from tests.test_remove_saved_login import MINE, SERVER, TENANT, World

LEAVING = ('Removed from your saved logins. The app and your agent stop having it once the server has taken it out; '
           'we are told.')


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Hosted(World):
    """The compose folder is not there for the app; the host broker takes what it is asked."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.compose.rename(self.compose.with_name('on-the-host'))
        self.asked, self.answers = [], True
        monkeypatch.setattr(host_broker, 'tenant_token', lambda tenant: 'made-up-token')

        def post(tenant, path, body, timeout):
            if not self.answers:
                raise host_broker.BrokerError('no such route', status=404)
            self.asked.append((path, body))
            return {'ok': True}

        monkeypatch.setattr(host_broker, '_post', post)

    def marks(self):
        return vault.read_vault(TENANT).get('not_removed', {})

    def names(self, cred='demo', consumer='openclaw'):
        return self.marks()[cred][consumer]['names']

    def row(self, cred='demo'):
        return next(r for r in vault.owner_logins(TENANT) if r['id'] == cred)


@pytest.fixture()
def hosted(tmp_path, monkeypatch):
    return Hosted(tmp_path, monkeypatch)


def test_the_mark_holds_names_and_fingerprints_and_the_host_is_asked(hosted):
    hosted.save()
    hosted.asked.clear()
    status, d = hosted.remove()
    assert status == 200 and d['ok'] and d['removed'] is False and d['message'] == LEAVING, d
    mark = hosted.marks()['demo']
    assert sorted(mark) == ['openclaw', 'openvoiceui']
    assert all(m['told'] is True and m['since'] and m['names'] == {'DEMO_RM_KEY': {'sha': sha(MINE)}} for m in mark.values())
    assert hosted.asked == [('/key-not-removed/pilot', {'id': 'demo', 'consumers': ['openclaw', 'openvoiceui']})]
    assert 'demo' not in hosted.stored() and hosted.files_holding(MINE) == []


def test_the_row_reads_not_added_with_the_note_also_while_the_app_still_has_the_value(hosted):
    hosted.save()
    hosted.remove()
    hosted.monkeypatch.setenv('DEMO_RM_KEY', MINE)        # the app was created anew before the server came
    row = hosted.row()
    assert row['saved'] is False and row['complete'] is False and row['leaving'] == LEAVING
    status = next(r for r in vault.get_credentials_status(TENANT) if r['id'] == 'demo')
    assert status['has_value'] is False and status['masked_value'] == '' and status['not_removed'] == LEAVING
    assert status['removable'] is False


def test_nothing_the_owner_did_not_save_is_marked_for_the_server(hosted):
    for cred in ('demo', 'included', 'pair'):
        assert hosted.remove(cred, json={'consumers': ['openclaw'], 'names': ['DEMO_RM_INCLUDED']})[0] == 404
    assert hosted.marks() == {} and hosted.asked == []
    hosted.save()
    hosted.remove()
    assert hosted.marks() and sorted(hosted.names()) == ['DEMO_RM_KEY']


def test_a_host_that_could_not_be_asked_is_not_claimed(hosted):
    hosted.save()
    hosted.answers = False
    status, d = hosted.remove()
    assert d['removed'] is False and 'we are told' not in d['message'], d
    assert 'Please ask whoever looks after your account to take it out.' in d['message']
    assert hosted.marks()['demo']['openclaw']['told'] is False and hosted.row()['leaving'] in d['message']


def test_every_value_saved_here_is_fingerprinted_not_only_the_last(hosted):
    """The host may have put an earlier one into the file and not the later one yet."""
    for n in ('', '-2', '-3'):
        hosted.save(value=MINE + n)
    hosted.remove()
    item = hosted.names()['DEMO_RM_KEY']
    assert item['sha'] == sha(MINE + '-3') and sorted(item['older']) == sorted([sha(MINE), sha(MINE + '-2')])


def test_a_new_save_takes_the_mark_back_and_keeps_what_stood_there_first(hosted):
    # the first save was made while the files could still be looked at
    elsewhere = hosted.compose.with_name('on-the-host')
    elsewhere.rename(hosted.compose)
    hosted.server_has('DEMO_RM_KEY')
    hosted.save()
    hosted.compose.rename(elsewhere)
    hosted.remove()
    first = hosted.names()['DEMO_RM_KEY']
    assert first == {'sha': sha(MINE), 'before': SERVER}
    hosted.save(value=MINE + '-2')
    assert 'demo' not in hosted.marks() and hosted.row()['leaving'] == ''
    hosted.remove()
    assert hosted.names()['DEMO_RM_KEY'] == {'sha': sha(MINE + '-2'), 'older': [sha(MINE)], 'before': SERVER}


def test_a_save_of_one_field_takes_back_only_that_name(hosted):
    hosted.save('pair', fields={'user': 'owner@example.org', 'word': MINE})
    hosted.remove('pair')
    hosted.save('pair', fields={'word': MINE + '-2'})
    assert sorted(hosted.names('pair')) == ['DEMO_RM_USER']


def test_a_platform_entry_is_what_stood_there_first(hosted):
    vault.set_credential(TENANT, 'included', value=SERVER, source='platform')
    hosted.save('included')
    hosted.remove('included')
    assert hosted.names('included')['DEMO_RM_INCLUDED'] == {'sha': sha(MINE), 'before': SERVER}


def test_only_the_host_takes_a_mark_off_and_only_the_one_it_measured(hosted):
    hosted.save()
    hosted.remove()
    since = {c: m['since'] for c, m in hosted.marks()['demo'].items()}
    path = vault._vault_creds_path(TENANT)
    path.chmod(0o640)
    assert vault.mark_removed(TENANT, 'demo', {'openclaw': 'an older removal'}) is None
    assert vault.mark_removed(TENANT, 'demo', {'openclaw': since['openclaw']}) == ['openvoiceui']
    assert vault.mark_removed(TENANT, 'demo', {'openvoiceui': since['openvoiceui']}) == []
    assert hosted.marks() == {} and path.stat().st_mode & 0o777 == 0o640 and hosted.row()['leaving'] == ''


def test_a_value_saved_in_quotes_leaves_a_file_the_app_can_reach(world):
    quoted = f'"{MINE} = with spaces"'
    world.save(value=quoted)
    status, d = world.remove()
    assert d['removed'] and world.files_holding(MINE) == [], d


def test_no_mark_where_there_is_no_host_to_ask_and_nothing_arrived(world):
    world.compose.rename(world.compose.with_name('elsewhere'))
    world.save()
    assert world.remove()[1]['removed'] is True and 'not_removed' not in vault.read_vault(TENANT)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)

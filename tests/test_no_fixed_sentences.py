"""The app speaks no sentence that is written in the code.

A reply that is only an action tag is the answer itself; when neither model gives a usable answer the screen says so
and nothing is spoken. No network: the gateway and the other model are stand-ins.
"""

from pathlib import Path

import pytest

import routes.conversation as conv
from tests.test_deferred_text_done import _StubGateway, _stream, app_client, spies  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _done(text):
    return [{'type': 'text_done', 'response': text, 'actions': []}]


@pytest.fixture(autouse=True)
def keep_session_state(monkeypatch):
    """Two empty turns move the app to a recovery session; put its state back for the tests after this file."""
    for name in ('_session_recovery_key', '_recovery_entered_at', '_recovery_last_activity_at',
                 '_recovery_last_exited_at', '_recovery_had_success', '_recovery_context_prime',
                 '_recovery_prime_built_at', '_double_empty_restart_count', '_double_empty_window_start'):
        monkeypatch.setattr(conv, name, getattr(conv, name))


def test_the_old_lines_are_gone():
    source = (ROOT / 'routes' / 'conversation.py').read_text() + (ROOT / 'services' / 'interim_status.py').read_text()
    for line in ('Here you go', 'brain glitched', 'took a bit longer', 'Still here, just',
                 'Still on it', 'almost there', 'Still working, running', 'running in the background.',
                 'You will hear the result'):
        assert line not in source, line


def test_a_reply_that_is_only_a_tag_is_silent(app_client, monkeypatch, spies):
    _, events = _stream(app_client, monkeypatch, [_done('[CANVAS:dashboard]')])
    kinds = [e['type'] for e in events]
    assert 'text_done' in kinds and 'no_audio' in kinds and 'audio' not in kinds
    assert spies['tts'] == []


def test_both_models_empty_says_so_on_the_screen_only(app_client, monkeypatch, spies):
    monkeypatch.setenv('ZAI_API_KEY', 'not-a-real-key')
    _, events = _stream(app_client, monkeypatch, [_done(''), _done('')])
    assert events[-1] == {'type': 'error', 'code': 'no_answer'}
    assert spies['zai_direct'], 'the other model is asked first'
    assert spies['tts'] == [] and spies['saved'] == []


class _Other:
    status_code = 200

    def json(self):
        return {'content': [{'type': 'text', 'text': 'It is sunny today.'}]}


def test_the_other_model_answers_when_the_first_is_empty(app_client, monkeypatch, spies):
    import services.zai_direct as zd
    monkeypatch.setenv('ZAI_API_KEY', 'x')
    monkeypatch.setattr(zd, 'zai_messages_post', lambda *a, **kw: _Other())
    _, events = _stream(app_client, monkeypatch, [_done(''), _done('')])
    assert [e for e in events if e['type'] == 'text_done'][-1]['response'] == 'It is sunny today.'
    assert spies['tts'] == ['It is sunny today.']


def test_without_a_stream_nothing_is_spoken_either(app_client, monkeypatch, spies):
    import sys
    monkeypatch.setattr(sys.modules['server'], 'get_zai_direct_response', lambda *a, **kw: None)
    monkeypatch.setattr(conv, 'gateway_manager', _StubGateway([_done('')]))
    data = app_client.post('/api/conversation', json={'message': 'what is the weather like'}).get_json()
    assert data['response'] == '' and data['no_answer'] is True and 'audio' not in data
    assert spies['tts'] == []


@pytest.mark.parametrize('title', ['routes/conversation.py', 'services/interim_status.py'])
def test_no_tool_code_name_is_spoken(title):
    source = (ROOT / title).read_text()
    assert 'running {tool_name}' not in source

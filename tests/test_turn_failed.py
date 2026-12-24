"""A turn the brain could not answer: "busy" hands the words back to be queued, "down" asks the other brain."""
import json

import pytest

import services.zai_direct as zd
from tests.test_deferred_text_done import _stream, app_client, spies  # noqa: F401  (fixtures)

FILLERS = ('still working on that', 'brain glitched', 'took a bit longer')


class _Reply:
    status_code = 200

    def json(self):
        return {'content': [{'text': 'The other brain answers you.'}]}


@pytest.fixture
def other(spies, monkeypatch):  # noqa: F811
    asked = []

    def _post(payload, **kw):
        asked.append(payload)
        return _Reply()

    monkeypatch.setattr(zd, 'zai_messages_post', _post)
    monkeypatch.setenv('ZAI_API_KEY', 'not-a-real-key')
    return asked


def _failed(error):
    return [[{'type': 'text_done', 'response': None, 'error': error, 'actions': []}]]


def _done(events):
    return [e for e in events if e.get('type') == 'text_done']


@pytest.mark.parametrize('error', [
    'Gateway stream timed out (inactivity)',
    'connect ECONNREFUSED 127.0.0.1:18789',
    '429 You exceeded your current quota',
])
def test_down_goes_to_the_other_brain(app_client, monkeypatch, spies, other, error):  # noqa: F811
    gw, events = _stream(app_client, monkeypatch, _failed(error))
    assert len(gw.calls) == 1
    assert len(other) == 1
    assert 'what is the weather like' in other[0]['messages'][0]['content']
    assert [e['response'] for e in _done(events)] == ['The other brain answers you.']
    assert not any(f in json.dumps(events) for f in FILLERS)
    assert not any(e.get('type') == 'error' for e in events)
    assert [s['ai_response'] for s in spies['saved']] == ['The other brain answers you.']


@pytest.mark.parametrize('error', [
    '429 rate limit exceeded',
    '503 another caller is using the card (voice first): card busy',
    'Overloaded: too many requests',
])
def test_busy_hands_the_words_back(app_client, monkeypatch, spies, other, error):  # noqa: F811
    gw, events = _stream(app_client, monkeypatch, _failed(error))
    assert {'type': 'error', 'code': 'busy'} in events
    assert other == []
    assert _done(events) == []
    assert not any(f in json.dumps(events) for f in FILLERS)
    assert spies['tts'] == []
    assert spies['saved'] == []
    assert error not in json.dumps(events)


def test_partial_answer_is_not_answered_twice(app_client, monkeypatch, spies, other):  # noqa: F811
    turns = [[{'type': 'delta', 'text': 'Here is the first half'},
              {'type': 'text_done', 'response': None, 'error': 'socket hang up', 'actions': []}]]
    gw, events = _stream(app_client, monkeypatch, turns)
    assert other == []


def test_good_answer_is_untouched(app_client, monkeypatch, spies, other):  # noqa: F811
    turns = [[{'type': 'text_done', 'response': 'It is sunny today.', 'actions': []}]]
    gw, events = _stream(app_client, monkeypatch, turns)
    assert other == []
    assert [e['response'] for e in _done(events)] == ['It is sunny today.']

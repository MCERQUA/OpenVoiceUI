"""A turn the brain could not answer: "busy" hands the words back to be queued, "down" asks the other brain."""
import json

import pytest

import routes.conversation as conv
import services.zai_direct as zd
from tests.test_deferred_text_done import _StubGateway, _stream, app_client, spies  # noqa: F401  (fixtures)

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


def _failed(error, *before, **flags):
    return [[*before, {'type': 'text_done', 'response': None, 'error': error, 'actions': [], **flags}]]


def _busy(events):
    said = [e for e in events if e.get('type') == 'error']
    assert len(said) == 1 and said[0]['code'] == 'busy', events
    return said[0]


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
    gw, events = _stream(app_client, monkeypatch, _failed(error, not_accepted=True))
    assert _busy(events) == {'type': 'error', 'code': 'busy', 'resend': True, 'started': False}
    assert len(gw.calls) == 1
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


# "Busy" is sent again only when nothing of the turn was started: in every other case the gateway was asked
# exactly once and the answer says resend false, so the app asks the person instead.

TOOL = {'type': 'action', 'action': {'type': 'tool', 'phase': 'start', 'name': 'send_text'}}
TEXT = {'type': 'delta', 'text': 'I am sending that now. '}


def _ask(client, monkeypatch, turns, message='text the supplier', **body):
    gw = _StubGateway(turns)
    monkeypatch.setattr(conv, 'gateway_manager', gw)
    resp = client.post('/api/conversation?stream=1',
                       json={'message': message, 'tts_provider': 'groq', **body})
    return gw, [json.loads(line) for line in resp.get_data(as_text=True).splitlines() if line.strip()]


@pytest.mark.parametrize('mode', [{'skip_tts': True}, {}], ids=['text', 'voice'])
@pytest.mark.parametrize('before, started', [
    ((), False),
    ((TOOL,), True),
    ((TEXT,), True),
], ids=['accepted', 'after-a-tool', 'after-text'])
def test_busy_after_acceptance_is_never_sent_again(app_client, monkeypatch, spies, other,  # noqa: F811
                                                   mode, before, started):
    gw, events = _ask(app_client, monkeypatch, _failed('429 rate limit exceeded', *before), **mode)
    assert len(gw.calls) == 1
    assert _busy(events) == {'type': 'error', 'code': 'busy', 'resend': False, 'started': started}
    assert other == []


@pytest.mark.parametrize('mode', [{'skip_tts': True}, {}], ids=['text', 'voice'])
@pytest.mark.parametrize('before', [(TOOL,), (TEXT,)], ids=['after-a-tool', 'after-text'])
def test_a_started_turn_is_not_sent_again_whatever_the_gateway_says(app_client, monkeypatch, spies,  # noqa: F811
                                                                    other, mode, before):
    gw, events = _ask(app_client, monkeypatch,
                      _failed('429 rate limit exceeded', *before, not_accepted=True), **mode)
    assert len(gw.calls) == 1
    assert _busy(events)['resend'] is False


def test_busy_on_a_second_send_of_the_same_turn_is_not_sent_again(app_client, monkeypatch, spies,  # noqa: F811
                                                                  other):
    turns = [[{'type': 'text_done', 'response': '', 'actions': []}]] + _failed('card busy', not_accepted=True)
    gw, events = _ask(app_client, monkeypatch, turns)
    assert len(gw.calls) == 2
    assert _busy(events)['resend'] is False


@pytest.mark.parametrize('flags, resend', [({}, False), ({'not_accepted': True}, True)])
def test_an_error_event_follows_the_same_rule(app_client, monkeypatch, spies, other, flags, resend):  # noqa: F811
    turns = [[{'type': 'error', 'error': 'busy', 'code': 'busy', **flags}]]
    gw, events = _ask(app_client, monkeypatch, turns)
    assert len(gw.calls) == 1
    assert _busy(events)['resend'] is resend


def _user_lines(spies):  # noqa: F811
    return [message for role, message in spies['logged'] if role == 'user']


def test_the_words_of_a_resent_turn_are_logged_once(app_client, monkeypatch, spies, other):  # noqa: F811
    conv._BUSY_RESENDS.clear()
    refused = _failed('card busy', not_accepted=True)
    _ask(app_client, monkeypatch, list(refused))
    _ask(app_client, monkeypatch, list(refused), busy_resend=True)
    _ask(app_client, monkeypatch, [[{'type': 'text_done', 'response': 'Sent.', 'actions': []}]], busy_resend=True)
    assert _user_lines(spies) == ['text the supplier']
    # The same words typed again by the person are a new turn.
    _ask(app_client, monkeypatch, list(refused))
    _ask(app_client, monkeypatch, list(refused))
    assert len(_user_lines(spies)) == 3


def test_the_resend_mark_alone_does_not_keep_words_out_of_the_log(app_client, monkeypatch, spies, other):  # noqa: F811
    conv._BUSY_RESENDS.clear()
    _ask(app_client, monkeypatch, [[{'type': 'text_done', 'response': 'Sent.', 'actions': []}]], busy_resend=True)
    assert _user_lines(spies) == ['text the supplier']

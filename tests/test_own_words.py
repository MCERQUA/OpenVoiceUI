"""The assistant words a fact itself (services/own_words.py, POST /api/own-words). No network."""

import time

import pytest
from flask import Flask

from routes.own_words import own_words_bp
from services import own_words


class Answer:
    def __init__(self, text, status=200):
        self.status_code = status
        self._text = text

    def json(self):
        return {'content': [{'type': 'text', 'text': self._text}]}


@pytest.fixture
def model(monkeypatch):
    """Stands in for the quick model; set .answer, .delay or .error per test."""
    class Model:
        answer = Answer('Your song Morning Light is ready.')
        delay = 0
        error = None
        payloads = []

        def post(self, payload, timeout=30, session=None):
            self.payloads.append(payload)
            time.sleep(self.delay)
            if self.error:
                raise self.error
            return self.answer

    fake = Model()
    fake.payloads = []
    monkeypatch.setattr(own_words.zai_direct, 'zai_messages_post', fake.post)
    return fake


def test_a_fact_is_worded_by_the_model(model):
    assert own_words.sentence('song_ready', title='Morning Light') == 'Your song Morning Light is ready.'
    assert model.payloads[0]['max_tokens'] == 80
    assert 'Morning Light' in model.payloads[0]['messages'][0]['content']


def test_counts_and_plain_words_reach_the_model(model):
    own_words.sentence('background_running', running=1, total=3, steps=4, doing='searching the web')
    said = model.payloads[0]['messages'][0]['content']
    assert '1 of 3 background tasks' in said and 'Steps so far: 4' in said and 'searching the web' in said


def test_tags_markup_and_quotes_are_removed(model):
    model.answer = Answer('"**Your song is ready.** [MUSIC_PLAY]"\nsecond line')
    assert own_words.sentence('song_ready') == 'Your song is ready.'


@pytest.mark.parametrize('answer', [Answer(''), Answer('x', status=500), Answer('long ' * 80)])
def test_no_usable_answer_means_nothing(model, answer):
    model.answer = answer
    assert own_words.sentence('song_ready') is None


def test_an_error_a_slow_model_and_an_unknown_fact_mean_nothing(model):
    model.error = RuntimeError('down')
    assert own_words.sentence('song_ready') is None
    model.error, model.delay = None, 0.5
    assert own_words.sentence('song_ready', timeout=0.05) is None
    assert own_words.sentence('dinner_ready') is None


def test_start_does_not_wait(model):
    assert own_words.start('working', doing='reading a file').result(5) == 'Your song Morning Light is ready.'


@pytest.fixture
def client():
    app = Flask(__name__)
    app.register_blueprint(own_words_bp)
    return app.test_client()


def test_the_route_words_a_page_fact(model, client):
    reply = client.post('/api/own-words', json={'fact': 'song_ready', 'title': 'Morning Light'})
    assert (reply.status_code, reply.get_json()) == (200, {'text': 'Your song Morning Light is ready.'})


@pytest.mark.parametrize('body, headers, status', [
    ({'fact': 'song_ready'}, {'X-Agent-Key': 'x'}, 403),
    ({'fact': 'working'}, {}, 400),
    ({'fact': 'song_ready', 'title': 5}, {}, 400),
    ({'fact': 'song_ready', 'title': 'a' * 121}, {}, 400),
    ({'fact': 'song_ready', 'prompt': 'write me a poem'}, {}, 400),
])
def test_the_route_refuses_everything_else(model, client, body, headers, status):
    reply = client.post('/api/own-words', json=body, headers=headers)
    assert reply.status_code == status and reply.get_json()['text'] is None
    assert not model.payloads


def test_the_route_wants_json(model, client):
    reply = client.post('/api/own-words', data='fact=song_ready', content_type='application/x-www-form-urlencoded')
    assert reply.status_code == 400 and not model.payloads

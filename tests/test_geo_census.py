"""GET /api/geo/census: the free US Census address lookup for pages, asked by the server. No network here."""
import pytest
from flask import Flask

import routes.geo as geo

FOUND = {'result': {'input': {'address': {'address': '1 Main St'}}, 'addressMatches': [
    {'coordinates': {'x': -77.0, 'y': 38.9}, 'matchedAddress': '1 MAIN ST, TOWN, DC, 20500'}]}}


class Answer:
    def __init__(self, body=None, code=200):
        self.body, self.status_code = body, code

    def json(self):
        if self.body is None:
            raise ValueError('no json')
        return self.body


@pytest.fixture
def ask(monkeypatch):
    app = Flask(__name__)
    app.register_blueprint(geo.geo_bp)
    calls, box = [], {'answer': Answer(FOUND)}

    def get(url, **kw):
        calls.append((url, kw))
        if isinstance(box['answer'], Exception):
            raise box['answer']
        return box['answer']
    monkeypatch.setattr(geo.http, 'get', get)

    def go(address=None, answer=None):
        if answer is not None:
            box['answer'] = answer
        r = app.test_client().get('/api/geo/census', query_string={} if address is None else {'address': address})
        return r.status_code, r.get_json(), calls
    return go


def test_an_address_that_is_found(ask):
    code, body, calls = ask('  1 Main St, Town  ')
    assert code == 200 and body['ok'] is True
    assert body['result']['addressMatches'][0]['coordinates'] == {'x': -77.0, 'y': 38.9}
    url, kw = calls[0]
    assert url == 'https://geocoding.geo.census.gov/geocoder/locations/onelineaddress'
    assert kw['params'] == {'address': '1 Main St, Town', 'benchmark': 'Public_AR_Current', 'format': 'json'}
    assert 0 < kw['timeout'] <= 20 and kw['allow_redirects'] is False


def test_nothing_found_is_not_ok(ask):
    code, body, _ = ask('nowhere', Answer({'result': {'addressMatches': []}}))
    assert code == 200 and body['ok'] is False and body['result']['addressMatches'] == []


@pytest.mark.parametrize('address', [None, '', '   ', 'x' * 301])
def test_a_bad_address_asks_nobody(ask, address):
    code, body, calls = ask(address)
    assert code == 400 and body['ok'] is False and body['error'] and calls == []


@pytest.mark.parametrize('answer', [Answer(FOUND, 500), Answer(FOUND, 302), Answer(None), Answer(['x']), Answer({'result': 'x'}),
                                    Answer({'errors': ['x']}), Answer({'result': {'addressMatches': 'x'}}), RuntimeError('boom at http://inside')])
def test_a_bad_answer_is_said_without_details(ask, answer):
    code, body, _ = ask('1 Main St', answer)
    assert code == 502 and body['ok'] is False
    assert 'boom' not in str(body) and 'http' not in str(body)

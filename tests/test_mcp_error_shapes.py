"""An answer whose error record has a nothing-code but words beside it is an error, not a success."""
import pytest

from services.mcp_connectors_proxy import _any_says_error as says_error

ERRORS = [
    {'error': {'code': 0, 'reason': 'no such record'}},
    {'error': {'code': 0, 'title': 'not allowed'}},
    {'error': {'code': 'ok', 'msg': 'the token has expired'}},
    {'error': {'code': 0, 'text': 'quota used up'}},
    {'error': {'code': 0, 'error': 'bad grant'}},
    {'error': {'code': 0, 'details': 'the token has expired'}},
    {'error': {'code': 0, 'message': 'no such record'}},
    {'data': {'result': {'error': {'code': 0, 'reason': 'declined'}}}},
    {'error': {'code': 7}},
]
NO_ERRORS = [
    {'error': {'code': 0}},
    {'error': {'code': 0, 'message': ''}},
    {'error': {'code': 'ok'}},
    {'error': {'code': 0, 'reason': '', 'title': None}},
    {'error': {'code': 0, 'title': 'OK', 'reason': 'none'}},
    {'error': {'code': 0, 'request_id': 'a1b2c3'}},
    {'error': None, 'data': {'id': 1}},
    {'ok': True, 'data': {'id': 1, 'title': 'My invoice', 'reason': 'site visit'}},
]


@pytest.mark.parametrize('answer', ERRORS)
def test_words_beside_a_nothing_code_are_an_error(answer):
    assert says_error(answer) is True


@pytest.mark.parametrize('answer', NO_ERRORS)
def test_no_error_is_not_read_as_one(answer):
    assert not says_error(answer)

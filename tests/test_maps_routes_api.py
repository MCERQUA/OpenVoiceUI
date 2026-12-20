"""routes/maps.py: /api/maps/directions uses the Routes API and keeps the
legacy Directions response shape for callers."""
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

import routes.maps as maps


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('GOOGLE_MAPS_API_KEY', 'test-key')
    app = Flask(__name__)
    app.register_blueprint(maps.maps_bp)
    return app.test_client()


ROUTES_OK = {'routes': [{
    'distanceMeters': 12345, 'duration': '950s',
    'polyline': {'encodedPolyline': 'abc'},
    'description': 'I-10 W',
    'legs': [{
        'distanceMeters': 12345, 'duration': '950s',
        'steps': [{'distanceMeters': 500, 'staticDuration': '60s',
                   'polyline': {'encodedPolyline': 'xyz'},
                   'navigationInstruction': {'maneuver': 'TURN_LEFT', 'instructions': 'Turn left'},
                   'travelMode': 'DRIVE'}],
    }],
}]}


def _resp(payload, code=200):
    r = MagicMock()
    r.status_code = code
    r.json.return_value = payload
    return r


def test_posts_to_routes_api_with_headers_and_mask(client):
    with patch.object(maps.http, 'post', return_value=_resp(ROUTES_OK)) as post:
        client.post('/api/maps/directions', json={'origin': 'A', 'destination': 'B', 'mode': 'cycling'})
    args, kw = post.call_args
    assert args[0] == 'https://routes.googleapis.com/directions/v2:computeRoutes'
    assert kw['headers']['X-Goog-Api-Key'] == 'test-key'
    assert 'routes.legs.steps' in kw['headers']['X-Goog-FieldMask']
    assert kw['json']['travelMode'] == 'BICYCLE'
    assert kw['json']['origin'] == {'address': 'A'}
    assert 'key' not in (kw.get('params') or {})


def test_legacy_shape_preserved(client):
    with patch.object(maps.http, 'post', return_value=_resp(ROUTES_OK)):
        d = client.post('/api/maps/directions', json={'origin': 'A', 'destination': 'B'}).get_json()
    assert d['ok'] is True and d['status'] == 'OK'
    route = d['routes'][0]
    assert route['overview_polyline'] == {'points': 'abc'}
    leg = route['legs'][0]
    assert leg['distance']['value'] == 12345 and leg['distance']['text'] == '12.3 km'
    assert leg['duration'] == {'text': '16 mins', 'value': 950}
    assert (leg['start_address'], leg['end_address']) == ('A', 'B')
    step = leg['steps'][0]
    assert step['html_instructions'] == 'Turn left' and step['maneuver'] == 'turn-left'
    assert step['polyline'] == {'points': 'xyz'} and step['duration']['value'] == 60


def test_waypoints_and_optimize(client):
    data = {'routes': [dict(ROUTES_OK['routes'][0], optimizedIntermediateWaypointIndex=[1, 0])]}
    with patch.object(maps.http, 'post', return_value=_resp(data)) as post:
        d = client.post('/api/maps/directions', json={
            'origin': 'A', 'destination': 'D', 'waypoints': ['B', 'C'], 'optimize': True}).get_json()
    j = post.call_args[1]['json']
    assert j['intermediates'] == [{'address': 'B'}, {'address': 'C'}]
    assert j['optimizeWaypointOrder'] is True
    assert d['routes'][0]['waypoint_order'] == [1, 0]


def test_zero_results(client):
    with patch.object(maps.http, 'post', return_value=_resp({})):
        d = client.post('/api/maps/directions', json={'origin': 'A', 'destination': 'B'}).get_json()
    assert d['ok'] is False and d['status'] == 'ZERO_RESULTS'


def test_error_mapping(client):
    err = {'error': {'code': 403, 'status': 'PERMISSION_DENIED', 'message': 'nope'}}
    with patch.object(maps.http, 'post', return_value=_resp(err, 403)):
        d = client.post('/api/maps/directions', json={'origin': 'A', 'destination': 'B'}).get_json()
    assert d['ok'] is False and d['status'] == 'REQUEST_DENIED'


def test_network_failure_502(client):
    with patch.object(maps.http, 'post', side_effect=RuntimeError('boom')):
        r = client.post('/api/maps/directions', json={'origin': 'A', 'destination': 'B'})
    assert r.status_code == 502


def test_validation_unchanged(client):
    assert client.post('/api/maps/directions', json={}).status_code == 400
    assert client.post('/api/maps/directions', json={'origin': 'A', 'destination': 'B', 'mode': 'fly'}).status_code == 400

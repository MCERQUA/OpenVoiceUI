"""routes/maps.py: geocode, roof and satellite are asked by the server, the key never reaches the page."""
from unittest.mock import MagicMock, patch
import pytest
from flask import Flask
import routes.maps as maps

SRV, BRW = 'srv-1', 'brw-1'      # invented


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('GOOGLE_MAPS_API_KEY', SRV)
    monkeypatch.delenv('GOOGLE_MAPS_BROWSER_KEY', raising=False)
    app = Flask(__name__)
    app.register_blueprint(maps.maps_bp)
    return app.test_client()


def resp(payload=None, code=200, content=b'', ctype='application/json'):
    r = MagicMock()
    r.status_code, r.content, r.headers = code, content, {'Content-Type': ctype}
    r.json.return_value = payload
    return r


def test_geocode(client):
    with patch.object(maps.http, 'get', return_value=resp({'status': 'OK', 'results': [{'formatted_address': 'X'}]})) as get:
        r = client.get('/api/maps/geocode?address=1 Main St')
    assert r.status_code == 200 and r.get_json()['ok'] is True and r.get_json()['results'][0]['formatted_address'] == 'X'
    a, kw = get.call_args
    assert a[0] == 'https://maps.googleapis.com/maps/api/geocode/json'
    assert kw['params'] == {'address': '1 Main St', 'key': SRV} and kw['timeout'] <= 20
    assert SRV.encode() not in r.data


def test_geocode_needs_an_address(client):
    with patch.object(maps.http, 'get') as get:
        assert client.get('/api/maps/geocode').status_code == 400
        assert client.get('/api/maps/geocode?address=' + 'x' * 301).status_code == 400
    get.assert_not_called()


def test_roof(client):
    data = {'name': 'buildings/1', 'solarPotential': {'roofSegmentStats': [{'pitchDegrees': 20}]}}
    with patch.object(maps.http, 'get', return_value=resp(data)) as get:
        r = client.get('/api/maps/roof?lat=36.7&lng=-119.8')
    a, kw = get.call_args
    assert a[0] == 'https://solar.googleapis.com/v1/buildingInsights:findClosest'
    assert kw['params'] == {'location.latitude': 36.7, 'location.longitude': -119.8}
    assert kw['headers']['X-Goog-Api-Key'] == SRV and kw['timeout'] <= 20
    assert r.status_code == 200 and r.get_json()['ok'] is True
    assert r.get_json()['solarPotential']['roofSegmentStats'][0]['pitchDegrees'] == 20 and SRV.encode() not in r.data


def test_roof_without_data_says_so_in_plain_words(client):
    with patch.object(maps.http, 'get', return_value=resp({'error': {'status': 'NOT_FOUND', 'message': 'x'}}, 404)):
        r = client.get('/api/maps/roof?lat=1&lng=2')
    assert r.status_code == 404 and r.get_json() == {'ok': False, 'status': 'NOT_FOUND', 'error': 'no roof data for this place'}


def test_satellite(client):
    with patch.object(maps.http, 'get', return_value=resp(content=b'\x89PNG', ctype='image/png')) as get:
        r = client.get('/api/maps/satellite?lat=36.7&lng=-119.8&zoom=20&size=640x400')
    a, kw = get.call_args
    assert a[0] == 'https://maps.googleapis.com/maps/api/staticmap'
    assert kw['params'] == {'center': '36.7,-119.8', 'zoom': 20, 'size': '640x400', 'scale': 2, 'maptype': 'satellite', 'key': SRV}
    assert r.status_code == 200 and r.data == b'\x89PNG' and r.headers['Content-Type'].startswith('image/png')


@pytest.mark.parametrize('q', ['', 'lat=1', 'lat=91&lng=0', 'lat=0&lng=181', 'lat=nan&lng=0', 'lat=x&lng=0', 'lat=inf&lng=0'])
def test_a_bad_place_never_reaches_google(client, q):
    with patch.object(maps.http, 'get') as get:
        assert client.get('/api/maps/roof?' + q).status_code == 400
        assert client.get('/api/maps/satellite?' + q).status_code == 400
    get.assert_not_called()


@pytest.mark.parametrize('q', ['zoom=22', 'zoom=0', 'zoom=x', 'size=641x400', 'size=10', 'size=0x5', 'size=640x400&zoom=99'])
def test_a_bad_picture_size_or_zoom_is_refused(client, q):
    with patch.object(maps.http, 'get') as get:
        assert client.get('/api/maps/satellite?lat=1&lng=2&' + q).status_code == 400
    get.assert_not_called()


@pytest.mark.parametrize('url', ['/api/maps/geocode?address=a', '/api/maps/roof?lat=1&lng=2', '/api/maps/satellite?lat=1&lng=2'])
def test_faults_never_show_the_key(client, url, monkeypatch):
    with patch.object(maps.http, 'get', side_effect=RuntimeError('https://x/?' + SRV + '')):
        r = client.get(url)
        assert r.status_code == 502 and SRV.encode() not in r.data
    with patch.object(maps.http, 'get', return_value=resp({'error_message': '' + SRV + '', 'status': 'REQUEST_DENIED', 'error': {'message': SRV}}, 403)):
        r = client.get(url)
        assert r.status_code == 502 and SRV.encode() not in r.data
    monkeypatch.delenv('GOOGLE_MAPS_API_KEY')
    assert client.get(url).status_code == 503


def test_config_gives_the_browser_key_when_there_is_one(client, monkeypatch):
    assert client.get('/api/maps/config').get_json()['google_maps_api_key'] == SRV
    monkeypatch.setenv('GOOGLE_MAPS_BROWSER_KEY', BRW)
    assert client.get('/api/maps/config').get_json() == {'ok': True, 'google_maps_api_key': BRW}


@pytest.mark.parametrize('ctype', ['text/html', 'image/svg+xml', ''])
def test_only_a_real_picture_is_passed_on(client, ctype):
    with patch.object(maps.http, 'get', return_value=resp(content=b'<svg/>', ctype=ctype)):
        r = client.get('/api/maps/satellite?lat=1&lng=2')
    assert r.status_code == 502 and b'svg' not in r.data


def test_every_paid_lookup_has_a_limit_per_day():
    from services.rate_limits import ENDPOINT_RATE_LIMITS
    paid = {'maps.maps_' + n for n in ('directions', 'geocode', 'roof', 'satellite')}
    assert all('/day' in ENDPOINT_RATE_LIMITS.get(p, '') for p in paid)
    app = Flask(__name__)
    app.register_blueprint(maps.maps_bp)
    assert paid <= set(app.view_functions)

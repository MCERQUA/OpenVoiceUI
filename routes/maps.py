"""
Google Maps integration — config + server-side directions proxy.

GET  /api/maps/config
  returns: { google_maps_api_key, ok } — canvas pages fetch this to load the
  Google Maps JS API dynamically (the key never gets baked into page HTML).

POST /api/maps/directions
  body: { origin, destination, waypoints?: [...], mode?: driving|walking|bicycling|transit }
  returns: a Directions-API-shaped JSON response (routes/legs/steps, distance,
  duration, overview_polyline, status) built from the Routes API.
  Lets the openclaw agent do server-side directions lookups (narrate a route
  over voice without building a canvas page) using the server-side key.

GET  /api/maps/geocode?address=...                       -> Google's geocoding JSON plus ok
GET  /api/maps/roof?lat=..&lng=..                        -> Google's roof data (Solar API building insights) plus ok
GET  /api/maps/satellite?lat=..&lng=..&zoom=..&size=WxH  -> the satellite picture
  The server asks Google, so a page can work with these without holding a key. Neither the key
  nor Google's error text ever appears in an answer.

Auth: there is NO per-route decorator here on purpose — the global
`require_auth` before_request gate in app.py covers every /api/* path that is
not in its public allowlists. /api/maps/* is intentionally NOT listed there,
so all endpoints require a Clerk session (browser / canvas authFetch) or the
internal X-Agent-Key (openclaw agent inside the Docker network). Same pattern
as routes/fal.py.

Key: GOOGLE_MAPS_API_KEY lives in <platform-dir>/.platform-keys.env, which is
mounted into every openvoiceui container via env_file. Read at request time so
a key rotation only needs a container restart, never a code change.
GOOGLE_MAPS_BROWSER_KEY (optional) is a second key, limited to our own addresses and to
what pages use: the Maps JavaScript API, and Geocoding, Directions and Places where a page
calls them itself. When it is set, /api/maps/config hands out that one.
"""
import logging
import math
import os
import re

import requests as http
from flask import Blueprint, Response, jsonify, request

logger = logging.getLogger(__name__)
maps_bp = Blueprint('maps', __name__)

# Routes API (the legacy Directions API is not activatable on new projects and
# answers LegacyApiNotActivated). The endpoint keeps returning the legacy
# Directions response shape so existing callers are unaffected.
ROUTES_URL = 'https://routes.googleapis.com/directions/v2:computeRoutes'
DIRECTIONS_URL = ROUTES_URL  # backwards-compatible alias

_FIELD_MASK = ','.join([
    'routes.distanceMeters',
    'routes.duration',
    'routes.polyline.encodedPolyline',
    'routes.warnings',
    'routes.description',
    'routes.optimizedIntermediateWaypointIndex',
    'routes.legs.distanceMeters',
    'routes.legs.duration',
    'routes.legs.polyline.encodedPolyline',
    'routes.legs.steps.distanceMeters',
    'routes.legs.steps.staticDuration',
    'routes.legs.steps.polyline.encodedPolyline',
    'routes.legs.steps.navigationInstruction',
    'routes.legs.steps.travelMode',
])

_ROUTES_TRAVEL_MODE = {'driving': 'DRIVE', 'walking': 'WALK',
                       'bicycling': 'BICYCLE', 'transit': 'TRANSIT'}

# Routes API error status -> legacy Directions status string
_ERROR_STATUS = {
    'NOT_FOUND': 'NOT_FOUND', 'INVALID_ARGUMENT': 'INVALID_REQUEST',
    'PERMISSION_DENIED': 'REQUEST_DENIED', 'UNAUTHENTICATED': 'REQUEST_DENIED',
    'RESOURCE_EXHAUSTED': 'OVER_QUERY_LIMIT',
}


def _secs(duration) -> int:
    """Routes API duration string ("950s") -> int seconds."""
    try:
        return int(round(float(str(duration or '0s').rstrip('s'))))
    except (TypeError, ValueError):
        return 0


def _dist(meters) -> dict:
    m = int(meters or 0)
    text = f'{m} m' if m < 1000 else f'{m / 1000:.1f} km'
    return {'text': text, 'value': m}


def _dur(duration) -> dict:
    s = _secs(duration)
    mins = max(1, round(s / 60)) if s else 0
    if mins >= 60:
        h, mm = divmod(mins, 60)
        text = f'{h} hour{"s" if h != 1 else ""} {mm} mins' if mm else f'{h} hour{"s" if h != 1 else ""}'
    else:
        text = f'{mins} min{"s" if mins != 1 else ""}'
    return {'text': text, 'value': s}


def _poly(obj) -> dict:
    return {'points': ((obj or {}).get('polyline') or {}).get('encodedPolyline', '')}


def _to_legacy(data: dict, origin: str, destination: str, stops: list) -> dict:
    """Map a Routes API computeRoutes response onto the legacy Directions shape."""
    if 'error' in data:
        err = data['error'] or {}
        status = _ERROR_STATUS.get(err.get('status'), 'UNKNOWN_ERROR')
        return {'status': status, 'error_message': err.get('message', ''), 'routes': []}
    routes_in = data.get('routes') or []
    if not routes_in:
        return {'status': 'ZERO_RESULTS', 'routes': []}
    routes = []
    for r in routes_in:
        addrs = [origin] + list(stops) + [destination]
        order = r.get('optimizedIntermediateWaypointIndex')
        if order and len(order) == len(stops):
            addrs = [origin] + [stops[i] for i in order] + [destination]
        legs = []
        for i, leg in enumerate(r.get('legs') or []):
            steps = []
            for st in leg.get('steps') or []:
                nav = st.get('navigationInstruction') or {}
                steps.append({
                    'distance': _dist(st.get('distanceMeters')),
                    'duration': _dur(st.get('staticDuration')),
                    'html_instructions': nav.get('instructions', ''),
                    'maneuver': (nav.get('maneuver') or '').lower().replace('_', '-'),
                    'polyline': _poly(st),
                    'travel_mode': st.get('travelMode', ''),
                })
            legs.append({
                'distance': _dist(leg.get('distanceMeters')),
                'duration': _dur(leg.get('duration')),
                'start_address': addrs[i] if i < len(addrs) else '',
                'end_address': addrs[i + 1] if i + 1 < len(addrs) else '',
                'steps': steps,
            })
        routes.append({
            'summary': r.get('description', ''),
            'legs': legs,
            'overview_polyline': _poly(r),
            'warnings': r.get('warnings') or [],
            'waypoint_order': order or [],
        })
    return {'status': 'OK', 'routes': routes}

# Google's accepted travel modes. The UI often says "cycling"; Google says
# "bicycling" — accept both.
_VALID_MODES = {'driving', 'walking', 'bicycling', 'transit'}
_MODE_ALIASES = {'cycling': 'bicycling', 'bike': 'bicycling', 'car': 'driving'}


def _api_key() -> str:
    return os.environ.get('GOOGLE_MAPS_API_KEY', '').strip()


@maps_bp.route('/api/maps/config', methods=['GET'])
def maps_config():
    """Return the key for canvas pages to load the JS API: the browser key when there is one."""
    key = os.environ.get('GOOGLE_MAPS_BROWSER_KEY', '').strip() or _api_key()
    if not key:
        return jsonify({'ok': False, 'error': 'Maps API key not configured'}), 503
    return jsonify({'ok': True, 'google_maps_api_key': key})


@maps_bp.route('/api/maps/directions', methods=['POST'])
def maps_directions():
    """Server-side Directions API lookup (REST, not JS).

    body: { origin, destination, waypoints?: [str, ...], mode?: str }
    Returns Google's JSON response as-is so callers get routes/legs/steps,
    distance and duration exactly as documented by Google.
    """
    key = _api_key()
    if not key:
        return jsonify({'ok': False, 'error': 'Maps API key not configured'}), 503

    body = request.get_json(silent=True) or {}
    origin = (body.get('origin') or '').strip()
    destination = (body.get('destination') or '').strip()
    if not origin or not destination:
        return jsonify({'ok': False, 'error': 'origin and destination are required'}), 400

    mode = (body.get('mode') or 'driving').strip().lower()
    mode = _MODE_ALIASES.get(mode, mode)
    if mode not in _VALID_MODES:
        return jsonify({'ok': False,
                        'error': f"invalid mode '{mode}' — use one of {sorted(_VALID_MODES)}"}), 400

    payload = {
        'origin': {'address': origin},
        'destination': {'address': destination},
        'travelMode': _ROUTES_TRAVEL_MODE[mode],
    }

    stops = []
    waypoints = body.get('waypoints') or []
    if waypoints:
        if not isinstance(waypoints, list):
            return jsonify({'ok': False, 'error': 'waypoints must be a list of strings'}), 400
        stops = [str(w).strip() for w in waypoints if str(w).strip()]
        if stops:
            payload['intermediates'] = [{'address': w} for w in stops]
            # optimizeWaypointOrder lets Google reorder intermediate stops for
            # the shortest overall route unless the caller pins the order.
            if body.get('optimize'):
                payload['optimizeWaypointOrder'] = True

    headers = {
        'Content-Type': 'application/json',
        'X-Goog-Api-Key': key,
        'X-Goog-FieldMask': _FIELD_MASK,
    }

    try:
        resp = http.post(ROUTES_URL, json=payload, headers=headers, timeout=20)
        data = _to_legacy(resp.json(), origin, destination, stops)
    except Exception as exc:
        logger.error('maps: directions lookup failed: %s', exc)
        return jsonify({'ok': False, 'error': f'directions lookup failed: {exc}'}), 502

    # Google returns 200 with a status field even on logical failures
    # (NOT_FOUND, ZERO_RESULTS, REQUEST_DENIED...). Pass it through so the
    # caller can narrate "no route found" instead of a generic error.
    data['ok'] = data.get('status') == 'OK'
    return jsonify(data), 200


GEOCODE_URL = 'https://maps.googleapis.com/maps/api/geocode/json'
ROOF_URL = 'https://solar.googleapis.com/v1/buildingInsights:findClosest'
SATELLITE_URL = 'https://maps.googleapis.com/maps/api/staticmap'
_PICTURES = ('image/png', 'image/jpeg', 'image/gif')
_SIZE = re.compile(r'([0-9]{1,3})x([0-9]{1,3})', re.ASCII)


def _refuse(code: int, error: str, **more):
    return jsonify({'ok': False, 'error': error, **more}), code


def _place():
    """(lat, lng) from the query, or None when it is no place on earth."""
    try:
        lat, lng = float(request.args.get('lat', '')), float(request.args.get('lng', ''))
    except ValueError:
        return None
    if not (math.isfinite(lat) and math.isfinite(lng) and abs(lat) <= 90 and abs(lng) <= 180):
        return None
    return lat, lng


def _ask(what: str, url: str, params: dict, headers: dict | None = None):
    """Google's answer, or None. The address asked may hold the key, so only the kind of fault is logged."""
    try:
        return http.get(url, params=params, headers=headers or {}, timeout=15)
    except Exception as exc:
        logger.error('maps: %s failed: %s', what, type(exc).__name__)
        return None


def _bad_answer(what: str, resp):
    if resp is not None:
        logger.error('maps: %s: Google answered %s', what, resp.status_code)
    return _refuse(502, f'{what} is not available right now')


def _json_plus_ok(what: str, resp, ok=lambda data: True):
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return _bad_answer(what, resp)
    data.pop('error_message', None)
    return jsonify({**data, 'ok': ok(data)})


@maps_bp.route('/api/maps/geocode', methods=['GET'])
def maps_geocode():
    """An address to a place. ok is true only when Google found one."""
    key = _api_key()
    if not key:
        return _refuse(503, 'Maps API key not configured')
    address = (request.args.get('address') or '').strip()
    if not address or len(address) > 300:
        return _refuse(400, 'address is required (300 characters at most)')
    resp = _ask('geocoding', GEOCODE_URL, {'address': address, 'key': key})
    if resp is None or resp.status_code != 200:
        return _bad_answer('geocoding', resp)
    return _json_plus_ok('geocoding', resp, lambda data: data.get('status') == 'OK')


@maps_bp.route('/api/maps/roof', methods=['GET'])
def maps_roof():
    """Roof planes (area, pitch, direction) of the building nearest to a place."""
    key = _api_key()
    if not key:
        return _refuse(503, 'Maps API key not configured')
    place = _place()
    if place is None:
        return _refuse(400, 'lat and lng are required')
    resp = _ask('roof data', ROOF_URL, {'location.latitude': place[0], 'location.longitude': place[1]},
                {'X-Goog-Api-Key': key})
    if resp is not None and resp.status_code == 404:
        return _refuse(404, 'no roof data for this place', status='NOT_FOUND')
    if resp is None or resp.status_code != 200:
        return _bad_answer('roof data', resp)
    return _json_plus_ok('roof data', resp)


@maps_bp.route('/api/maps/satellite', methods=['GET'])
def maps_satellite():
    """The satellite picture of a place."""
    key = _api_key()
    if not key:
        return _refuse(503, 'Maps API key not configured')
    place = _place()
    if place is None:
        return _refuse(400, 'lat and lng are required')
    size = _SIZE.fullmatch(request.args.get('size', '640x640'))
    zoom = request.args.get('zoom', '20')
    if not size or not all(1 <= int(n) <= 640 for n in size.groups()):
        return _refuse(400, 'size is WIDTHxHEIGHT, each 1 to 640')
    if not re.fullmatch(r'[0-9]{1,2}', zoom, re.ASCII) or not 1 <= int(zoom) <= 21:
        return _refuse(400, 'zoom is 1 to 21')
    resp = _ask('the satellite picture', SATELLITE_URL, {
        'center': f'{place[0]},{place[1]}', 'zoom': int(zoom), 'size': size.group(0),
        'scale': 2, 'maptype': 'satellite', 'key': key})
    kind = resp.headers.get('Content-Type', '') if resp is not None else ''
    if resp is None or resp.status_code != 200 or kind.split(';')[0].strip() not in _PICTURES:
        return _bad_answer('the satellite picture', resp)
    return Response(resp.content, content_type=kind)

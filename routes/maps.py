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

Auth: there is NO per-route decorator here on purpose — the global
`require_auth` before_request gate in app.py covers every /api/* path that is
not in its public allowlists. /api/maps/* is intentionally NOT listed there,
so both endpoints require a Clerk session (browser / canvas authFetch) or the
internal X-Agent-Key (openclaw agent inside the Docker network). Same pattern
as routes/fal.py.

Key: GOOGLE_MAPS_API_KEY lives in <platform-dir>/.platform-keys.env, which is
mounted into every openvoiceui container via env_file. Read at request time so
a key rotation only needs a container restart, never a code change.
"""
import logging
import os

import requests as http
from flask import Blueprint, jsonify, request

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
    """Return the Google Maps API key for canvas pages to load the JS API."""
    key = _api_key()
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

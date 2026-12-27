"""Server-side proxy for the free US Census address lookup.

A page in the browser cannot ask the Census service itself (no CORS),
so this blueprint asks it from the server and passes the answer back.

Signing in is checked for every /api/ address in app.py, so no check here.

The Census answer carries longitude as x and latitude as y.
"""

import logging

import requests as http
from flask import Blueprint, jsonify, request

logger = logging.getLogger(__name__)

geo_bp = Blueprint("geo", __name__)

CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
UNAVAILABLE = "the address lookup is not available right now"


@geo_bp.route("/api/geo/census", methods=["GET"])
def census_lookup():
    raw = request.args.get("address")
    address = "" if raw is None else raw.strip()

    if not address:
        return jsonify({"ok": False, "error": "address is required"}), 400
    if len(address) > 300:
        return jsonify({"ok": False, "error": "address is too long"}), 400

    try:
        response = http.get(
            CENSUS_URL,
            params={
                "address": address,
                "benchmark": "Public_AR_Current",
                "format": "json",
            },
            timeout=15,
            allow_redirects=False,
        )
    except Exception as exc:
        logger.warning("Census address lookup failed: %s", type(exc).__name__)
        return jsonify({"ok": False, "error": UNAVAILABLE}), 502

    if response.status_code != 200:
        logger.warning(
            "Census address lookup returned status %s", response.status_code
        )
        return jsonify({"ok": False, "error": UNAVAILABLE}), 502

    try:
        data = response.json()
    except Exception as exc:
        logger.warning("Census address lookup failed: %s", type(exc).__name__)
        return jsonify({"ok": False, "error": UNAVAILABLE}), 502

    if not isinstance(data, dict):
        logger.warning(
            "Census address lookup returned unexpected type: %s", type(data).__name__
        )
        return jsonify({"ok": False, "error": UNAVAILABLE}), 502

    result = data.get("result")
    if not isinstance(result, dict):
        logger.warning(
            "Census address lookup returned unexpected result type: %s",
            type(result).__name__,
        )
        return jsonify({"ok": False, "error": UNAVAILABLE}), 502

    matches = result.get("addressMatches")
    if not isinstance(matches, list):
        logger.warning(
            "Census address lookup returned unexpected addressMatches type: %s",
            type(matches).__name__,
        )
        return jsonify({"ok": False, "error": UNAVAILABLE}), 502

    body = dict(data)
    body["ok"] = bool(matches)
    return jsonify(body), 200

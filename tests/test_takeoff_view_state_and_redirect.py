"""Tests for host 044 conditions (b) per-tenant/per-user view-state isolation and (d) /pages/takeoff-viewer.html redirect."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from flask import Flask

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from routes.canvas import canvas_bp  # noqa: E402
from services.biz import takeoff as _takeoff  # noqa: E402


def test_view_state_per_tenant_and_per_user_isolation(tmp_path: Path) -> None:
    """Condition (b): view-state persists collapsible nav ui per tenant & per user, refusing cross-tenant reads."""
    root_a = tmp_path / "tenant-a"
    root_b = tmp_path / "tenant-b"
    sess_owner_a = _takeoff.session_hash_for("owner-a", "sess-1")
    sess_owner_b = _takeoff.session_hash_for("owner-b", "sess-2")
    assert sess_owner_a != sess_owner_b

    # Positive: Owner A saves collapsible nav ui + active job on Tenant A
    saved_a = _takeoff.save_view_state(
        root_a,
        "tenant-a",
        session_hash=sess_owner_a,
        payload={
            "job": "sample-barn-20261214",
            "ui": {"nav_expanded_sections": ["takeoffs"], "nav_collapsed_sections": ["customers"]},
        },
        author="owner-a",
    )
    assert saved_a["tenant"] == "tenant-a"
    assert saved_a["state"]["ui"]["nav_expanded_sections"] == ["takeoffs"]

    # Positive: Owner A reads back their own state
    got_a = _takeoff.get_view_state(root_a, "tenant-a", own_session_hash=sess_owner_a)
    assert got_a["state"]["job"] == "sample-barn-20261214"
    assert got_a["state"]["ui"]["nav_collapsed_sections"] == ["customers"]

    # Negative 1 (per-user isolation): Owner B writes distinct nav state; Owner A's own state is unchanged
    _takeoff.save_view_state(
        root_a,
        "tenant-a",
        session_hash=sess_owner_b,
        payload={"ui": {"nav_expanded_sections": [], "nav_collapsed_sections": ["takeoffs"]}},
        author="owner-b",
    )
    re_a = _takeoff.get_view_state(root_a, "tenant-a", own_session_hash=sess_owner_a)
    re_b = _takeoff.get_view_state(root_a, "tenant-a", own_session_hash=sess_owner_b)
    assert re_a["state"]["ui"]["nav_expanded_sections"] == ["takeoffs"]
    assert re_b["state"]["ui"]["nav_collapsed_sections"] == ["takeoffs"]

    # Negative 2 (tenant jail): Tenant B sees empty state, never Tenant A's state
    got_b = _takeoff.get_view_state(root_b, "tenant-b", own_session_hash=sess_owner_a)
    assert got_b["state"] == {}
    assert got_b["sessions_count"] == 0

    # Negative 3 (cross-tenant file tamper): Tenant B reading Tenant A's directory raises 403 tenant_mismatch
    with pytest.raises(_takeoff.TakeoffError) as exc_info:
        _takeoff.get_view_state(root_a, "tenant-b", own_session_hash=sess_owner_a)
    assert exc_info.value.status == 403
    assert exc_info.value.code == "tenant_mismatch"

    # Negative 4 (unknown fields rejected): {"state": ...} refused 400
    with pytest.raises(_takeoff.TakeoffError) as exc_bad:
        _takeoff.save_view_state(
            root_a,
            "tenant-a",
            session_hash=sess_owner_a,
            payload={"state": {"nav_expanded_sections": ["takeoffs"]}},
            author="owner-a",
        )
    assert exc_bad.value.status == 400
    assert exc_bad.value.code == "unknown_fields"


def test_takeoff_viewer_legacy_url_redirects_into_jamdash() -> None:
    """Condition (d): /pages/takeoff-viewer.html?job=<job> redirects cleanly into /hub/#/takeoffs/<job>/measurements."""
    app = Flask(__name__)
    app.register_blueprint(canvas_bp)
    client = app.test_client()

    # Positive 1: job parameter -> JamDash Takeoffs Measurements tab
    r1 = client.get("/pages/takeoff-viewer.html?job=sample-ridge-20261213")
    assert r1.status_code == 302
    assert r1.headers["Location"].endswith("/hub/#/takeoffs/sample-ridge-20261213/measurements")

    # Positive 2: job + rev parameter -> preserves valid rev query
    r2 = client.get("/pages/takeoff-viewer.html?job=sample-ridge-20261213&rev=rev-a")
    assert r2.status_code == 302
    assert r2.headers["Location"].endswith("/hub/#/takeoffs/sample-ridge-20261213/measurements?rev=rev-a")

    # Positive 3: no job parameter -> JamDash Takeoffs list
    r3 = client.get("/pages/takeoff-viewer.html")
    assert r3.status_code == 302
    assert r3.headers["Location"].endswith("/hub/#/takeoffs")

    # Negative: path traversal / injection in job param is NEVER reflected into Location
    r_bad = client.get("/pages/takeoff-viewer.html?job=../../evil%0d%0aSet-Cookie:x=1")
    assert r_bad.status_code == 302
    assert r_bad.headers["Location"].endswith("/hub/#/takeoffs")
    assert "evil" not in r_bad.headers["Location"]

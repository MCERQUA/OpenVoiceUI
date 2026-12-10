"""
Regression tests for GET /health/ready degraded-200 behavior when the OpenClaw
gateway is unreachable/asleep (host 196 / host 224).

Controls:
  1. Positive control: Gateway unreachable (Errno 111 / closed port) with
     OPENCLAW_GATEWAY unset in env and core TTS healthy -> HTTP 200 with
     degraded=True, status="degraded", gateway="down", preserving existing keys.
  2. Negative control: Non-gateway readiness failure (TTS unavailable or
     raising) -> HTTP 503 with degraded=False, status="unhealthy" (both when
     gateway is reachable and when gateway is down).
  3. Healthy control: Gateway reachable + TTS healthy -> HTTP 200 with
     degraded=False, status="ok", gateway="up", healthy=True.
"""

import socket

import pytest
from flask import Flask, jsonify

import services.health as health_mod
from services.health import CheckResult, HealthChecker, readiness_http_response


def _closed_local_port() -> int:
    """Bind an ephemeral local port and immediately close it so connect gets ECONNREFUSED."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _make_mini_ready_client(checker: HealthChecker):
    """Lightweight Flask test client mirroring server.py:/health/ready without monolith deps."""
    mini = Flask(__name__)

    @mini.route("/health/ready", methods=["GET"])
    def _ready():
        result = checker.readiness()
        payload, code = readiness_http_response(result)
        return jsonify(payload), code

    return mini.test_client()


class TestHealthReadyGatewayDegraded:
    """Unit + Flask HTTP tests for degraded-200 on unreachable gateway vs 503 on core failure."""

    def test_positive_control_gateway_unreachable_openclaw_unset_returns_200_degraded(
        self, monkeypatch
    ):
        """Reproduces openvoiceui-test-dev: OPENCLAW_GATEWAY unset, gateway socket refused,
        TTS healthy -> GET /health/ready returns HTTP 200 with degraded=True, gateway='down'."""
        dead_port = _closed_local_port()
        monkeypatch.delenv("OPENCLAW_GATEWAY", raising=False)
        monkeypatch.setenv("CLAWDBOT_AUTH_TOKEN", "dummy-gateway-token")
        monkeypatch.setenv("CLAWDBOT_GATEWAY_URL", f"ws://127.0.0.1:{dead_port}")
        monkeypatch.setattr(
            health_mod,
            "_check_tts",
            lambda: CheckResult(
                healthy=True,
                message="1 TTS provider(s) registered",
                details={"providers": ["supertonic"]},
            ),
        )

        checker = HealthChecker()
        client = _make_mini_ready_client(checker)
        resp = client.get("/health/ready")
        data = resp.get_json()

        assert resp.status_code == 200
        assert data["degraded"] is True
        assert data["status"] == "degraded"
        assert data["gateway"] == "down"
        assert data["healthy"] is False
        assert isinstance(data["message"], str) and data["message"]
        assert data["details"]["gateway"]["healthy"] is False
        assert data["details"]["tts"]["healthy"] is True

    def test_negative_control_non_gateway_failure_still_returns_503_when_gateway_up(
        self, monkeypatch
    ):
        """Real non-gateway readiness failure (TTS unavailable) MUST still return HTTP 503
        even when the gateway is reachable."""
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        monkeypatch.delenv("OPENCLAW_GATEWAY", raising=False)
        monkeypatch.setenv("CLAWDBOT_AUTH_TOKEN", "dummy-gateway-token")
        monkeypatch.setenv("CLAWDBOT_GATEWAY_URL", f"ws://127.0.0.1:{port}")
        monkeypatch.setattr(
            health_mod,
            "_check_tts",
            lambda: CheckResult(healthy=False, message="No TTS providers available"),
        )

        try:
            checker = HealthChecker()
            client = _make_mini_ready_client(checker)
            resp = client.get("/health/ready")
            data = resp.get_json()
        finally:
            listener.close()

        assert resp.status_code == 503
        assert data["healthy"] is False
        assert data["degraded"] is False
        assert data["status"] == "unhealthy"
        assert data["gateway"] == "up"
        assert data["details"]["tts"]["healthy"] is False

    def test_negative_control_non_gateway_exception_returns_503_even_when_gateway_down(
        self, monkeypatch
    ):
        """If a non-gateway check raises while the gateway is also down, /health/ready
        must NOT mask it as degraded-200; it MUST return HTTP 503."""
        dead_port = _closed_local_port()
        monkeypatch.delenv("OPENCLAW_GATEWAY", raising=False)
        monkeypatch.setenv("CLAWDBOT_AUTH_TOKEN", "dummy-gateway-token")
        monkeypatch.setenv("CLAWDBOT_GATEWAY_URL", f"ws://127.0.0.1:{dead_port}")

        def _boom():
            raise RuntimeError("TTS registry corrupted")

        monkeypatch.setattr(health_mod, "_check_tts", _boom)

        checker = HealthChecker()
        client = _make_mini_ready_client(checker)
        resp = client.get("/health/ready")
        data = resp.get_json()

        assert resp.status_code == 503
        assert data["healthy"] is False
        assert data["degraded"] is False
        assert data["status"] == "unhealthy"
        assert data["gateway"] == "down"
        assert data["details"]["tts"]["healthy"] is False

    def test_healthy_control_gateway_reachable_and_tts_ok_returns_200_ok(
        self, monkeypatch
    ):
        """When gateway is reachable and core TTS is healthy -> HTTP 200, status='ok',
        degraded=False, healthy=True, gateway='up'."""
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]

        monkeypatch.delenv("OPENCLAW_GATEWAY", raising=False)
        monkeypatch.setenv("CLAWDBOT_AUTH_TOKEN", "dummy-gateway-token")
        monkeypatch.setenv("CLAWDBOT_GATEWAY_URL", f"ws://127.0.0.1:{port}")
        monkeypatch.setattr(
            health_mod,
            "_check_tts",
            lambda: CheckResult(
                healthy=True,
                message="1 TTS provider(s) registered",
                details={"providers": ["supertonic"]},
            ),
        )

        try:
            checker = HealthChecker()
            client = _make_mini_ready_client(checker)
            resp = client.get("/health/ready")
            data = resp.get_json()
        finally:
            listener.close()

        assert resp.status_code == 200
        assert data["healthy"] is True
        assert data["degraded"] is False
        assert data["status"] == "ok"
        assert data["gateway"] == "up"
        assert data["details"]["gateway"]["healthy"] is True
        assert data["details"]["tts"]["healthy"] is True


class TestServerRouteEndToEnd:
    """End-to-end test against the real server.py:/health/ready route when full app deps exist."""

    def test_real_server_health_ready_controls(self, monkeypatch):
        flask_cors = pytest.importorskip("flask_cors")
        assert flask_cors is not None

        import server

        server.app.config["TESTING"] = True
        client = server.app.test_client()

        # 1. Positive control: gateway unreachable, OPENCLAW_GATEWAY unset -> 200 degraded
        dead_port = _closed_local_port()
        monkeypatch.delenv("OPENCLAW_GATEWAY", raising=False)
        monkeypatch.setenv("CLAWDBOT_AUTH_TOKEN", "dummy-gateway-token")
        monkeypatch.setenv("CLAWDBOT_GATEWAY_URL", f"ws://127.0.0.1:{dead_port}")
        monkeypatch.setattr(
            health_mod,
            "_check_tts",
            lambda: CheckResult(
                healthy=True,
                message="1 TTS provider(s) registered",
                details={"providers": ["supertonic"]},
            ),
        )
        r_deg = client.get("/health/ready")
        d_deg = r_deg.get_json()
        assert r_deg.status_code == 200
        assert d_deg["degraded"] is True
        assert d_deg["status"] == "degraded"
        assert d_deg["gateway"] == "down"

        # 2. Negative control: TTS failure -> 503 unhealthy
        monkeypatch.setattr(
            health_mod,
            "_check_tts",
            lambda: CheckResult(healthy=False, message="No TTS providers available"),
        )
        r_fail = client.get("/health/ready")
        d_fail = r_fail.get_json()
        assert r_fail.status_code == 503
        assert d_fail["degraded"] is False
        assert d_fail["status"] == "unhealthy"

        # 3. Healthy control: gateway reachable + TTS ok -> 200 ok
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        monkeypatch.setenv("CLAWDBOT_GATEWAY_URL", f"ws://127.0.0.1:{port}")
        monkeypatch.setattr(
            health_mod,
            "_check_tts",
            lambda: CheckResult(
                healthy=True,
                message="1 TTS provider(s) registered",
                details={"providers": ["supertonic"]},
            ),
        )
        try:
            r_ok = client.get("/health/ready")
            d_ok = r_ok.get_json()
        finally:
            listener.close()
        assert r_ok.status_code == 200
        assert d_ok["healthy"] is True
        assert d_ok["degraded"] is False
        assert d_ok["status"] == "ok"
        assert d_ok["gateway"] == "up"

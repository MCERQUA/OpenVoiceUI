"""
Health probe endpoints for liveness and readiness checks.
ADR-006: Separate liveness + readiness probes (Kubernetes-compatible).

Liveness  (/health/live)  — is the process running?
Readiness (/health/ready) — can it serve requests? (Gateway + TTS loaded)
"""

import os
import socket
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse


@dataclass
class CheckResult:
    healthy: bool
    message: str
    details: Optional[Dict] = field(default=None)
    degraded: bool = False


class HealthChecker:
    """Liveness and readiness health checks."""

    def __init__(self):
        self.start_time = time.time()

    def liveness(self) -> CheckResult:
        """Liveness probe — always 200 if the process is alive."""
        return CheckResult(
            healthy=True,
            message="Process is running",
            details={"uptime_seconds": round(time.time() - self.start_time, 1)},
        )

    def readiness(self) -> CheckResult:
        """Readiness probe.

        Core (non-gateway) checks (TTS) are hard readiness requirements: a
        failure returns healthy=False, degraded=False (HTTP 503).

        The OpenClaw gateway is a soft dependency: when core checks pass but
        the gateway is unreachable/asleep/down (including when OPENCLAW_GATEWAY
        is unset), readiness returns healthy=False, degraded=True so
        /health/ready serves HTTP 200 with a degraded status.
        """
        checks: Dict[str, Dict] = {}
        gateway_healthy = True
        core_ok = True

        # --- Gateway check (soft dependency -> degraded 200 when down) ---
        try:
            gateway_ok = _check_gateway()
            checks["gateway"] = gateway_ok.__dict__
            if not gateway_ok.healthy:
                gateway_healthy = False
        except Exception as exc:
            checks["gateway"] = {"healthy": False, "message": str(exc)}
            gateway_healthy = False

        # --- TTS providers check (core readiness requirement -> 503 when down) ---
        try:
            tts_ok = _check_tts()
            checks["tts"] = tts_ok.__dict__
            if not tts_ok.healthy:
                core_ok = False
        except Exception as exc:
            checks["tts"] = {"healthy": False, "message": str(exc)}
            core_ok = False

        if core_ok and gateway_healthy:
            return CheckResult(
                healthy=True,
                degraded=False,
                message="All checks passed",
                details=checks,
            )

        if core_ok and not gateway_healthy:
            return CheckResult(
                healthy=False,
                degraded=True,
                message="Degraded: gateway unreachable",
                details=checks,
            )

        return CheckResult(
            healthy=False,
            degraded=False,
            message="One or more checks failed",
            details=checks,
        )


def readiness_http_response(result: CheckResult):
    """Build (payload_dict, http_status_code) for GET /health/ready.

    - Healthy (core + gateway ok): HTTP 200, status="ok", degraded=False, gateway="up".
    - Degraded (core ok, gateway down/unreachable/asleep): HTTP 200,
      status="degraded", degraded=True, gateway="down".
    - Unhealthy (core/non-gateway failure): HTTP 503, status="unhealthy",
      degraded=False, gateway="up"|"down".
    """
    gw_info = (result.details or {}).get("gateway") or {}
    gw_state = "up" if gw_info.get("healthy") else "down"

    if result.healthy:
        status = "ok"
        code = 200
    elif result.degraded:
        status = "degraded"
        code = 200
    else:
        status = "unhealthy"
        code = 503

    payload = {
        "healthy": result.healthy,
        "degraded": result.degraded,
        "status": status,
        "gateway": gw_state,
        "message": result.message,
        "details": result.details,
    }
    return payload, code


# ---------------------------------------------------------------------------
# Individual check helpers
# ---------------------------------------------------------------------------

def _active_gateway_id() -> str:
    """Return the active voice profile's configured gateway_id (defaults to 'openclaw')."""
    try:
        import routes.profiles as _rp
        from profiles.manager import get_profile_manager

        active_id = getattr(_rp, "_active_profile_id", None)
        if active_id:
            prof = get_profile_manager().get_profile(active_id)
            if prof is not None:
                ac = getattr(prof, "adapter_config", None)
                if ac is None and isinstance(prof, dict):
                    ac = prof.get("adapter_config")
                if isinstance(ac, dict) and ac.get("gateway_id"):
                    return str(ac["gateway_id"])
    except Exception:
        pass
    return "openclaw"


def _comms_brain_target() -> Tuple[str, int]:
    """Resolve host:port for the comms-brain voice-bridge (default openclaw:18797)."""
    raw = os.getenv("COMMS_BRAIN_URL") or os.getenv("VOICE_BRIDGE_URL") or ""
    if raw:
        parsed = urlparse(raw)
        host = parsed.hostname or "openclaw"
        port = parsed.port or (443 if parsed.scheme == "https" else 18797)
        return host, port
    gw_url = os.getenv("CLAWDBOT_GATEWAY_URL", "")
    host = (urlparse(gw_url).hostname if gw_url else None) or "openclaw"
    return host, int(os.getenv("VOICE_BRIDGE_PORT", "18797"))


def _check_registered(gateway_id: str):
    """The registered framework's own cheap probe, or None when no framework of that name is registered."""
    try:
        from services.gateway_manager import gateway_manager
        gw = gateway_manager.get(gateway_id)
        if gw is None:
            return None
        if not gw.is_configured():
            return CheckResult(healthy=False, message=f"{gateway_id} is not set up")
        healthy, latency = gw.check_health()
    except Exception:   # no detail: /health/ready is answered without a sign-in
        return CheckResult(healthy=False, message=f"{gateway_id} could not be checked")
    if not healthy:
        return CheckResult(healthy=False, message=f"{gateway_id} is not reachable")
    if latency is None:   # the framework has no live probe: its settings are all that was looked at
        return CheckResult(healthy=True, message=f"{gateway_id} is set up", details={"checked": "settings"})
    return CheckResult(healthy=True, message=f"{gateway_id} is reachable", details={"checked": "live"})


def _check_comms_brain() -> CheckResult:
    """Cheap local HTTP /health probe for comms-brain voice-bridge (:18797)."""
    host, port = _comms_brain_target()
    url = f"http://{host}:{port}/health"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            if resp.status == 200:
                return CheckResult(
                    healthy=True,
                    message=f"comms-brain voice-bridge reachable ({host}:{port})",
                    details={"gateway_id": "comms-brain", "host": host, "port": port},
                )
            return CheckResult(
                healthy=False,
                message=f"comms-brain voice-bridge HTTP {resp.status} ({host}:{port})",
                details={"gateway_id": "comms-brain", "host": host, "port": port},
            )
    except Exception as exc:
        return CheckResult(
            healthy=False,
            message=f"comms-brain voice-bridge unreachable ({host}:{port}): {exc}",
            details={"gateway_id": "comms-brain", "host": host, "port": port},
        )


def _check_gateway() -> CheckResult:
    """Check gateway REACHABILITY without making a third-party HTTP call.

    Readiness must be cheap: no WebSocket handshake, no vendor API. When the
    active profile routes through `comms-brain`, probe the local voice-bridge
    (:18797 /health) instead of the legacy OpenClaw gateway (:18789) so putting
    the OpenClaw daemon to sleep does not fail readiness with HTTP 503.
    Otherwise, (1) confirm OpenClaw gateway env vars are set, (2) prefer the
    persistent GatewayConnection's live `_connected` flag, else fall back to a
    cheap local TCP connect to the OpenClaw gateway host:port.
    """
    active = _active_gateway_id()
    if active == "comms-brain":
        return _check_comms_brain()
    if active != "openclaw":
        registered = _check_registered(active)
        if registered is not None:
            return registered

    token = os.getenv("CLAWDBOT_AUTH_TOKEN")
    if not token:
        return CheckResult(healthy=False, message="CLAWDBOT_AUTH_TOKEN not set")
    gateway_url = os.getenv("CLAWDBOT_GATEWAY_URL", "")
    if not gateway_url:
        return CheckResult(healthy=False, message="CLAWDBOT_GATEWAY_URL not set")

    # (1) Prefer the persistent connection's live `_connected` flag if a
    # GatewayRouter/connection is already established (no handshake, no I/O).
    try:
        from services.gateways import openclaw as _oc
        router = getattr(_oc, "_router", None) or getattr(_oc, "gateway_router", None)
        conns = getattr(router, "_connections", None) if router is not None else None
        if isinstance(conns, dict) and conns:
            if any(getattr(c, "_connected", False) for c in conns.values()):
                return CheckResult(healthy=True, message="Gateway connected (live)")
        # No live connection object → fall through to a cheap socket probe rather
        # than trusting env-var presence alone.
    except Exception:
        pass

    # (2) Cheap local TCP reachability probe (no handshake, no vendor call).
    try:
        parsed = urlparse(gateway_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme in ("wss", "https") else 18789)
        with socket.create_connection((host, port), timeout=1.5):
            return CheckResult(healthy=True, message=f"Gateway reachable ({host}:{port})")
    except Exception as exc:
        return CheckResult(healthy=False, message=f"Gateway unreachable: {exc}")


# Cached TTS provider-id list (module-level, TTL). Readiness must not
# instantiate providers (which triggers Supertonic health GET / ElevenLabs
# voices fetch — third-party calls per probe). We only need the registered
# ids, which are static config, so cache them.
_TTS_LIST_CACHE: Dict[str, object] = {"ids": None, "fetched_at": 0.0}
_TTS_LIST_TTL = 300  # 5 minutes


def _get_tts_provider_ids() -> List[str]:
    """Return registered TTS provider ids from the registry WITHOUT instantiating.

    Cached for _TTS_LIST_TTL. Prefers a non-instantiating registry accessor
    (`available_providers()` / `_PROVIDERS` keys) so no provider __init__ runs.
    """
    now = time.time()
    cached = _TTS_LIST_CACHE.get("ids")
    if cached is not None and (now - float(_TTS_LIST_CACHE.get("fetched_at", 0))) < _TTS_LIST_TTL:
        return cached  # type: ignore[return-value]

    ids: List[str] = []
    try:
        import tts_providers as _tp
        # Prefer the raw registry keys — no instantiation, no network.
        registry = getattr(_tp, "_PROVIDERS", None)
        if isinstance(registry, dict) and registry:
            ids = list(registry.keys())
        else:
            fn = getattr(_tp, "available_providers", None)
            if callable(fn):
                ids = list(fn())
    except Exception:
        ids = []

    _TTS_LIST_CACHE["ids"] = ids
    _TTS_LIST_CACHE["fetched_at"] = now
    return ids


def _check_tts() -> CheckResult:
    """Check that at least one TTS provider is REGISTERED (no instantiation)."""
    try:
        ids = _get_tts_provider_ids()
        if not ids:
            return CheckResult(healthy=False, message="No TTS providers available")
        return CheckResult(
            healthy=True,
            message=f"{len(ids)} TTS provider(s) registered",
            details={"providers": ids},
        )
    except ImportError:
        return CheckResult(healthy=False, message="tts_providers module not importable")


# Module-level singleton — imported by server.py
health_checker = HealthChecker()

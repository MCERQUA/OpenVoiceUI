"""Tests for honoring OPENCLAW_GATEWAY=off/0/false/disabled (msg 185 / ma-80f9691f).

Positive controls:
  - OPENCLAW_GATEWAY in {off, OFF, 0, false, disabled} disables config, health TCP probe,
    _ensure_connected() 10-attempt WS retry loop, and boot warmup. Zero socket/WS calls.
Negative controls:
  - OPENCLAW_GATEWAY unset or "on"/"1" preserves normal is_configured() and _connect() path.
"""

import asyncio
import pathlib
import socket
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.gateways.openclaw import (
    GatewayConnection,
    GatewayRouter,
    OpenClawGateway,
    is_openclaw_gateway_disabled,
)


@pytest.mark.parametrize("val", ["off", "OFF", "Off", "0", "false", "FALSE", "disabled", " disabled "])
def test_openclaw_gateway_off_positive_controls(monkeypatch, val):
    monkeypatch.setenv("OPENCLAW_GATEWAY", val)
    monkeypatch.setenv("CLAWDBOT_AUTH_TOKEN", "dummy-local-auth-val")

    assert is_openclaw_gateway_disabled() is True
    assert GatewayConnection().is_configured() is False
    assert GatewayRouter().is_configured() is False

    gw = OpenClawGateway()
    assert gw.is_configured() is False
    assert gw.is_healthy() is False

    # Health check must NOT open a TCP socket to :18789 / :18791
    with patch.object(socket, "create_connection", side_effect=AssertionError("socket must not be opened")):
        assert gw.check_health() == (False, None)

    # _ensure_connected must short-circuit cleanly with 0 _connect attempts
    conn = GatewayConnection()
    conn._ws_lock = asyncio.Lock()
    conn._connect = AsyncMock(side_effect=AssertionError("_connect must not be called"))
    result = asyncio.run(conn._ensure_connected())
    assert result is False
    assert conn._connect.await_count == 0


@pytest.mark.parametrize("val", [None, "", "on", "1", "true", "enabled"])
def test_openclaw_gateway_on_negative_controls(monkeypatch, val):
    if val is None:
        monkeypatch.delenv("OPENCLAW_GATEWAY", raising=False)
    else:
        monkeypatch.setenv("OPENCLAW_GATEWAY", val)
    monkeypatch.setenv("CLAWDBOT_AUTH_TOKEN", "dummy-local-auth-val")

    assert is_openclaw_gateway_disabled() is False
    assert GatewayConnection().is_configured() is True
    assert GatewayRouter().is_configured() is True
    assert OpenClawGateway().is_configured() is True

    # Negative control: _ensure_connected DOES invoke _connect() normally
    conn = GatewayConnection()
    conn._ws_lock = asyncio.Lock()
    conn._connect = AsyncMock(return_value=None)
    asyncio.run(conn._ensure_connected())
    assert conn._connect.await_count == 1


def test_server_boot_warmup_honors_gateway_off():
    """Verify server.py checks is_openclaw_gateway_disabled() in both _warm_gateway_connection and thread launch."""
    server_src = pathlib.Path(__file__).resolve().parent.parent / "server.py"
    text = server_src.read_text(encoding="utf-8")
    assert "is_openclaw_gateway_disabled" in text
    assert "Gateway boot warm-up skipped (OPENCLAW_GATEWAY disabled)" in text
    assert "Gateway boot warm-up thread not started (OPENCLAW_GATEWAY disabled)" in text

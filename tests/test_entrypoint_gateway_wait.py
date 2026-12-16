"""Tests for entrypoint.sh gateway wait cap and skip flags (host 171)."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = REPO_ROOT / "entrypoint.sh"


def _reserve_unused_port() -> int:
    """Bind an ephemeral loopback port, record it, and close so it is unused."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_entrypoint(extra_env: dict[str, str], timeout: float = 25.0) -> tuple[subprocess.CompletedProcess[str], float]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    env.update(extra_env)
    t0 = time.monotonic()
    proc = subprocess.run(
        ["/bin/sh", str(ENTRYPOINT), "sh", "-c", "echo APP_STARTED"],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    elapsed = time.monotonic() - t0
    return proc, elapsed


def test_gateway_off_no_env_flag_caps_at_10s():
    """Positive control: closed port with default settings exits wait in ~10s (<= 30s bar)."""
    port = _reserve_unused_port()
    proc, elapsed = _run_entrypoint(
        {"CLAWDBOT_GATEWAY_URL": f"ws://127.0.0.1:{port}"},
        timeout=25.0,
    )
    assert proc.returncode == 0, proc.stderr
    assert "APP_STARTED" in proc.stdout
    assert "not up after 10s" in proc.stdout
    assert 9.5 <= elapsed <= 15.0, f"expected ~10s cap, got {elapsed:.2f}s"


@pytest.mark.parametrize(
    "env_override",
    [
        {"OPENCLAW_GATEWAY": "off"},
        {"OPENCLAW_GATEWAY": "OFF"},
        {"OPENCLAW_GATEWAY": "false"},
        {"OPENCLAW_GATEWAY": "0"},
        {"OPENCLAW_GATEWAY": "disabled"},
        {"SKIP_GATEWAY_WAIT": "1"},
    ],
)
def test_gateway_off_flag_skips_wait_immediately(env_override: dict[str, str]):
    """Positive control: explicit off/skip flags bypass wait in < 1s."""
    port = _reserve_unused_port()
    env = {"CLAWDBOT_GATEWAY_URL": f"ws://127.0.0.1:{port}"}
    env.update(env_override)
    proc, elapsed = _run_entrypoint(env, timeout=10.0)
    assert proc.returncode == 0, proc.stderr
    assert "APP_STARTED" in proc.stdout
    assert "skipping gateway wait" in proc.stdout
    assert elapsed < 1.0, f"expected immediate skip (<1s), got {elapsed:.2f}s"


def test_gateway_wait_max_seconds_override():
    """GATEWAY_WAIT_MAX_SECONDS overrides the default 10s cap."""
    port = _reserve_unused_port()
    proc, elapsed = _run_entrypoint(
        {
            "CLAWDBOT_GATEWAY_URL": f"ws://127.0.0.1:{port}",
            "GATEWAY_WAIT_MAX_SECONDS": "4",
        },
        timeout=15.0,
    )
    assert proc.returncode == 0, proc.stderr
    assert "APP_STARTED" in proc.stdout
    assert "not up after 4s" in proc.stdout
    assert 3.5 <= elapsed <= 7.0, f"expected ~4s cap, got {elapsed:.2f}s"


def test_gateway_on_delayed_port_waits_and_proceeds_immediately():
    """Negative control: gateway-on port opening at t=3s is waited for and unblocks immediately."""
    port = _reserve_unused_port()
    stop_event = threading.Event()
    bound_event = threading.Event()
    server_err: list[BaseException] = []

    def _delayed_listener() -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            time.sleep(3.0)
            srv.bind(("127.0.0.1", port))
            srv.listen(5)
            srv.settimeout(0.5)
            bound_event.set()
            while not stop_event.is_set():
                try:
                    conn, _ = srv.accept()
                    conn.close()
                except socket.timeout:
                    continue
        except BaseException as exc:  # pragma: no cover
            server_err.append(exc)
        finally:
            srv.close()

    t = threading.Thread(target=_delayed_listener, daemon=True)
    t.start()
    try:
        proc, elapsed = _run_entrypoint(
            {"CLAWDBOT_GATEWAY_URL": f"ws://127.0.0.1:{port}"},
            timeout=20.0,
        )
    finally:
        stop_event.set()
        t.join(timeout=5.0)

    assert not server_err, f"listener failed: {server_err}"
    assert bound_event.is_set(), "listener never bound"
    assert proc.returncode == 0, proc.stderr
    assert "APP_STARTED" in proc.stdout
    assert "not up after" not in proc.stdout
    assert 2.5 <= elapsed < 9.0, f"expected wait for 3s listener (2.5s..9s), got {elapsed:.2f}s"

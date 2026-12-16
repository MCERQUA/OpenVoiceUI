"""Unit tests for comms-brain readiness probe in services/health.py."""

import io
import os
import unittest
from unittest.mock import patch

import services.health as health


class _FakeResp:
    def __init__(self, status=200, body=b'{"ok": true}'):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestHealthCommsBrain(unittest.TestCase):
    def test_comms_brain_active_probes_voice_bridge_200(self):
        with patch.object(health, "_active_gateway_id", return_value="comms-brain"), \
             patch.dict(os.environ, {"CLAWDBOT_GATEWAY_URL": "ws://openclaw:18789"}, clear=False), \
             patch("urllib.request.urlopen", return_value=_FakeResp(200)) as mock_open:
            res = health._check_gateway()
            self.assertTrue(res.healthy)
            self.assertIn("comms-brain", res.message)
            self.assertEqual(mock_open.call_args[0][0], "http://openclaw:18797/health")

    def test_comms_brain_active_unreachable_returns_unhealthy(self):
        with patch.object(health, "_active_gateway_id", return_value="comms-brain"), \
             patch.dict(os.environ, {"CLAWDBOT_GATEWAY_URL": "ws://openclaw:18789"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=OSError("Connection refused")):
            res = health._check_gateway()
            self.assertFalse(res.healthy)
            self.assertIn("comms-brain voice-bridge unreachable", res.message)

    def test_openclaw_active_still_checks_18789(self):
        with patch.object(health, "_active_gateway_id", return_value="openclaw"), \
             patch.dict(
                 os.environ,
                 {"CLAWDBOT_AUTH_TOKEN": "tok", "CLAWDBOT_GATEWAY_URL": "ws://127.0.0.1:18789"},
                 clear=False,
             ), \
             patch("socket.create_connection", side_effect=OSError("Connection refused")):
            res = health._check_gateway()
            self.assertFalse(res.healthy)
            self.assertIn("Gateway unreachable", res.message)


if __name__ == "__main__":
    unittest.main()

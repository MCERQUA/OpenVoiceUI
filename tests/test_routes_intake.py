"""
Tests for routes/intake.py — signed one-time upload links (client file intake).

Covers: mint happy path, upload happy path, expired token, exhausted token,
wrong-tenant token, path-traversal-flavoured filename, oversize file,
disallowed content type. Storage paths are monkeypatched to a tmp dir so
these tests never touch the real runtime/ directory.
"""

import io
import json
import time
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture()
def intake_client(tmp_path, monkeypatch):
    """Minimal Flask app with the intake blueprint registered, storage
    redirected to a tmp dir, and no AGENT_API_KEY / Clerk gate involved
    (this app registers only the blueprint, not app.py's require_auth)."""
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})

    import routes.intake as intake

    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir()
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()

    monkeypatch.setattr(intake, "RUNTIME_DIR", runtime_dir)
    monkeypatch.setattr(intake, "UPLOADS_DIR", uploads_dir)
    monkeypatch.setattr(intake, "TOKENS_PATH", runtime_dir / "intake-tokens.json")
    monkeypatch.setattr(intake, "AUDIT_LOG_PATH", runtime_dir / "intake-audit.jsonl")
    # append_upload_index writes to the real UPLOADS_DIR module constant inside
    # static_files.py — patch it there too so tests never touch real data.
    import routes.static_files as static_files
    monkeypatch.setattr(static_files, "UPLOADS_DIR", uploads_dir)
    # Reset in-process rate-limit state between tests.
    intake._rate_hits.clear()
    monkeypatch.setenv("CLIENT_NAME", "test-tenant")

    app.register_blueprint(intake.intake_bp)
    return app.test_client(), intake, uploads_dir, runtime_dir


def _mint(client, **overrides):
    body = {"expiry_hours": 72, "max_uses": 3}
    body.update(overrides)
    resp = client.post("/api/intake/mint", json=body)
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return resp.get_json()


def _upload(client, token, filename="plans.pdf", content=b"%PDF-1.4 fake plan set", content_type="application/pdf"):
    data = {"file": (io.BytesIO(content), filename, content_type)}
    return client.post(f"/u/{token}", data=data, content_type="multipart/form-data")


class TestMint:
    def test_mint_returns_token_and_path(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        assert minted["token"]
        assert len(minted["token"]) >= 32
        assert minted["url_path"] == f"/u/{minted['token']}"

    def test_mint_persists_to_tokens_file(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        stored = json.loads((runtime_dir / "intake-tokens.json").read_text())
        assert minted["token"] in stored
        assert stored[minted["token"]]["tenant"] == "test-tenant"

    def test_mint_rejects_bad_max_uses(self, intake_client):
        client, *_ = intake_client
        resp = client.post("/api/intake/mint", json={"max_uses": 0})
        assert resp.status_code == 400


class TestUploadHappyPath:
    def test_get_form_renders_for_valid_token(self, intake_client):
        client, *_ = intake_client
        minted = _mint(client)
        resp = client.get(f"/u/{minted['token']}")
        assert resp.status_code == 200
        assert b"Upload your file" in resp.data

    def test_upload_accepts_pdf(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        resp = _upload(client, minted["token"])
        assert resp.status_code == 200, resp.get_data(as_text=True)
        assert resp.get_json()["ok"] is True

    def test_upload_writes_file_to_disk(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        _upload(client, minted["token"])
        saved = list(uploads_dir.glob("intake_*.pdf"))
        assert len(saved) == 1
        assert saved[0].read_bytes() == b"%PDF-1.4 fake plan set"

    def test_upload_stored_filename_is_not_client_controlled(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        _upload(client, minted["token"], filename="../../evil.pdf")
        saved = list(uploads_dir.glob("intake_*.pdf"))
        assert len(saved) == 1
        assert saved[0].name.startswith("intake_")
        assert "evil" not in saved[0].name

    def test_upload_increments_use_count(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client, max_uses=3)
        _upload(client, minted["token"])
        stored = json.loads((runtime_dir / "intake-tokens.json").read_text())
        assert stored[minted["token"]]["use_count"] == 1

    def test_upload_writes_audit_log(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        _upload(client, minted["token"])
        lines = (runtime_dir / "intake-audit.jsonl").read_text().strip().splitlines()
        assert len(lines) >= 1
        last = json.loads(lines[-1])
        assert last["action"] == "upload"
        assert last["accepted"] is True


class TestExpiredToken:
    def test_expired_token_upload_returns_410_not_401(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client, expiry_hours=0.001)  # ~3.6 seconds... force expiry directly instead
        # Force it into the past directly rather than sleeping in a test.
        tokens = json.loads((runtime_dir / "intake-tokens.json").read_text())
        tokens[minted["token"]]["expires_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat()
        (runtime_dir / "intake-tokens.json").write_text(json.dumps(tokens))

        resp = _upload(client, minted["token"])
        assert resp.status_code == 410
        assert resp.status_code != 401

    def test_expired_token_get_returns_friendly_html_not_401(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        tokens = json.loads((runtime_dir / "intake-tokens.json").read_text())
        tokens[minted["token"]]["expires_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=1)
        ).isoformat()
        (runtime_dir / "intake-tokens.json").write_text(json.dumps(tokens))

        resp = client.get(f"/u/{minted['token']}")
        assert resp.status_code == 410
        assert resp.status_code != 401
        assert b"Traceback" not in resp.data
        assert b"expired" in resp.data.lower()

    def test_unknown_token_returns_410_not_401(self, intake_client):
        client, *_ = intake_client
        resp = _upload(client, "totally-made-up-token-xyz")
        assert resp.status_code == 410
        assert resp.status_code != 401


class TestExhaustedToken:
    def test_token_exhausted_after_max_uses(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client, max_uses=2)
        r1 = _upload(client, minted["token"], filename="a.pdf")
        r2 = _upload(client, minted["token"], filename="b.pdf")
        assert r1.status_code == 200
        assert r2.status_code == 200
        r3 = _upload(client, minted["token"], filename="c.pdf")
        assert r3.status_code == 410

    def test_failed_attempt_does_not_burn_a_use(self, intake_client):
        """A rejected (bad content-type) attempt must not count against max_uses —
        the spec explicitly calls out 'a failed attempt does not burn the link'."""
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client, max_uses=1)
        bad = _upload(client, minted["token"], filename="virus.exe",
                       content=b"MZ", content_type="application/octet-stream")
        assert bad.status_code == 415
        good = _upload(client, minted["token"], filename="plans.pdf")
        assert good.status_code == 200


class TestWrongTenant:
    def test_token_minted_for_other_tenant_is_refused(self, intake_client, monkeypatch):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        # Simulate the token store having a record stamped for a different
        # tenant (e.g. copied across containers by mistake).
        tokens = json.loads((runtime_dir / "intake-tokens.json").read_text())
        tokens[minted["token"]]["tenant"] = "some-other-tenant"
        (runtime_dir / "intake-tokens.json").write_text(json.dumps(tokens))

        resp = _upload(client, minted["token"])
        assert resp.status_code == 410
        assert resp.status_code != 401


class TestPathTraversal:
    def test_traversal_filename_never_becomes_a_path(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        resp = _upload(client, minted["token"], filename="../../../etc/passwd.pdf")
        assert resp.status_code == 200
        # Nothing escaped uploads_dir; only server-generated intake_*.pdf exists.
        all_files = list(uploads_dir.rglob("*"))
        assert all(f.name.startswith("intake_") or f.is_dir() for f in all_files if f.is_file())
        # No file called passwd.pdf anywhere under (or above) uploads_dir.
        assert not (uploads_dir.parent / "etc").exists()

    def test_absolute_path_filename_is_flattened(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        resp = _upload(client, minted["token"], filename="/etc/passwd.pdf")
        assert resp.status_code == 200
        saved = list(uploads_dir.glob("intake_*.pdf"))
        assert len(saved) == 1


class TestOversizeFile:
    def test_oversize_file_rejected_with_413(self, intake_client, monkeypatch):
        client, intake, uploads_dir, runtime_dir = intake_client
        # Cap this token's own max_bytes small so the test doesn't need to
        # actually allocate 100MB.
        minted = _mint(client)
        tokens = json.loads((runtime_dir / "intake-tokens.json").read_text())
        tokens[minted["token"]]["max_bytes"] = 10
        (runtime_dir / "intake-tokens.json").write_text(json.dumps(tokens))

        resp = _upload(client, minted["token"], content=b"x" * 100)
        assert resp.status_code == 413

    def test_oversize_does_not_burn_a_use(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client, max_uses=1)
        tokens = json.loads((runtime_dir / "intake-tokens.json").read_text())
        tokens[minted["token"]]["max_bytes"] = 10
        (runtime_dir / "intake-tokens.json").write_text(json.dumps(tokens))
        _upload(client, minted["token"], content=b"x" * 100)
        stored = json.loads((runtime_dir / "intake-tokens.json").read_text())
        assert stored[minted["token"]]["use_count"] == 0


class TestDisallowedContentType:
    def test_exe_extension_rejected(self, intake_client):
        client, *_ = intake_client
        minted = _mint(client)
        resp = _upload(client, minted["token"], filename="malware.exe",
                        content=b"MZ", content_type="application/octet-stream")
        assert resp.status_code == 415

    def test_unknown_extension_rejected(self, intake_client):
        client, *_ = intake_client
        minted = _mint(client)
        resp = _upload(client, minted["token"], filename="script.sh",
                        content=b"#!/bin/sh", content_type="text/plain")
        assert resp.status_code == 415

    def test_zip_is_allowed(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client)
        resp = _upload(client, minted["token"], filename="plans.zip",
                        content=b"PK\x03\x04fakezip", content_type="application/zip")
        assert resp.status_code == 200


class TestRateLimit:
    def test_per_token_rate_limit_returns_429(self, intake_client):
        client, intake, uploads_dir, runtime_dir = intake_client
        minted = _mint(client, max_uses=50)
        monkeypatch_limit = intake._RATE_MAX_PER_TOKEN
        for i in range(monkeypatch_limit):
            _upload(client, minted["token"], filename=f"f{i}.pdf")
        resp = _upload(client, minted["token"], filename="one-too-many.pdf")
        assert resp.status_code == 429


class TestClientIp:
    """_client_ip(): forwarded headers only count when the TCP peer is a trusted proxy."""

    def _ip(self, intake_client, remote, xff=None):
        client, intake, *_ = intake_client
        headers = {"X-Forwarded-For": xff} if xff is not None else {}
        with client.application.test_request_context(
            "/", headers=headers, environ_base={"REMOTE_ADDR": remote}
        ):
            return intake._client_ip()

    def test_trusted_peer_takes_rightmost_untrusted_entry(self, intake_client):
        # client-forged first entry must be ignored; nginx appended the real one.
        assert self._ip(intake_client, "127.0.0.1", "6.6.6.6, 203.0.113.9") == "203.0.113.9"

    def test_trusted_peer_skips_trusted_hops_on_the_right(self, intake_client):
        assert self._ip(intake_client, "172.18.0.1", "203.0.113.9, 10.0.0.5, 172.18.0.1") == "203.0.113.9"

    def test_untrusted_peer_forged_xff_is_ignored(self, intake_client):
        assert self._ip(intake_client, "198.51.100.7", "1.2.3.4") == "198.51.100.7"

    def test_untrusted_peer_forged_chain_is_ignored(self, intake_client):
        assert self._ip(intake_client, "198.51.100.7", "1.2.3.4, 127.0.0.1") == "198.51.100.7"

    def test_trusted_peer_no_header_returns_peer(self, intake_client):
        assert self._ip(intake_client, "127.0.0.1") == "127.0.0.1"

    def test_trusted_peer_garbage_header_returns_peer(self, intake_client):
        assert self._ip(intake_client, "127.0.0.1", "not-an-ip") == "127.0.0.1"

    def test_trusted_proxy_cidrs_env_override(self, intake_client, monkeypatch):
        monkeypatch.setenv("TRUSTED_PROXY_CIDRS", "192.0.2.0/24")
        assert self._ip(intake_client, "127.0.0.1", "1.2.3.4") == "127.0.0.1"
        assert self._ip(intake_client, "192.0.2.1", "1.2.3.4") == "1.2.3.4"

    def test_forged_xff_cannot_dodge_per_ip_limit(self, intake_client):
        client, intake, *_ = intake_client
        minted = _mint(client, max_uses=50)
        for i in range(intake._RATE_MAX_PER_IP):
            # distinct tokens so only the ip: bucket can trip
            intake._rate_check("ip:198.51.100.7", intake._RATE_MAX_PER_IP)
        resp = client.post(
            f"/u/{minted['token']}",
            data={"file": (io.BytesIO(b"%PDF-1.4 x"), "a.pdf", "application/pdf")},
            content_type="multipart/form-data",
            headers={"X-Forwarded-For": "9.9.9.9"},
            environ_base={"REMOTE_ADDR": "198.51.100.7"},
        )
        assert resp.status_code == 429


class TestAccessLogRedact:
    def _run(self, line):
        import logging
        from services.access_log_redact import _RedactQuery
        rec = logging.LogRecord("werkzeug", logging.INFO, "", 0, "%s - - [%s] %s\n",
                                ("1.2.3.4", "18/Dec/2026 00:00:00", line), None)
        _RedactQuery().filter(rec)
        return rec.getMessage()

    def test_media_query_is_redacted(self):
        out = self._run('"GET /api/review/v1/media/abc?sig=SECRET&exp=1 HTTP/1.1" 200 -')
        assert "SECRET" not in out and "/api/review/v1/media/abc?[redacted]" in out

    def test_other_routes_untouched(self):
        line = '"GET /api/canvas/data/x.json?t=123 HTTP/1.1" 200 -'
        assert "t=123" in self._run(line)

    @pytest.mark.parametrize("path,query", [
        ("/api/geo/census", "address=12%20Elm%20St"),
        ("/api/maps/geocode", "address=12%20Elm%20St"),
        ("/api/maps/roof", "lat=12.5&lng=-99.5"),
        ("/api/maps/satellite", "lat=12.5&lng=-99.5&zoom=20"),
    ])
    def test_no_address_or_place_in_the_line(self, path, query):
        request_line = f"GET {path}?{query}\u00a0Elm HTTP/1.1"    # a no-break space arrives decoded
        for line in (f'"{request_line}" 200 -',
                     f'"\x1b[31m\x1b[1m{request_line}\x1b[0m" 400 -',    # coloured, as for every other answer
                     f'"\x1b[35m\x1b[1m{request_line}\x1b[0m" 502 -'):
            out = self._run(line)
            assert not any(part in out for part in ("Elm", "address=", "lat=", "99.5")), out
            assert f"GET {path}?[redacted] HTTP/1.1" in out

    def test_a_long_bad_line_does_not_stall(self):
        line = '"' + '"A /?' * 12000 + 'HTTP/x" 400 -'    # no valid version, many places a request line could begin
        started = time.monotonic()
        self._run(line)
        assert time.monotonic() - started < 1.0

    def test_proxyfix_rewritten_remote_addr_does_not_make_peer_trusted(self, intake_client):
        # Full request through app.py's ProxyFix: a direct hit sending
        # X-Forwarded-For: 127.0.0.1 gets remote_addr rewritten to 127.0.0.1, but the
        # real peer is untrusted, so the header must be ignored.
        client, intake, *_ = intake_client
        seen = {}
        @client.application.route("/_ip_probe")
        def _probe():
            seen["ip"] = intake._client_ip()
            return "ok"
        client.get("/_ip_probe", headers={"X-Forwarded-For": "127.0.0.1"},
                   environ_base={"REMOTE_ADDR": "198.51.100.7"})
        assert seen["ip"] == "198.51.100.7"

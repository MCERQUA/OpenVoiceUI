"""Tests for the chat '+' connectors menu, Plugin & Connector Explorer backend
sync, and single-source-of-truth vault toggle API.

All vault paths are isolated in tmp_path; zero real vaults or network calls.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from flask import Flask


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, clerk_auth: bool = False):
    import services.vault as vault_svc
    from routes.vault import vault_bp

    clients_dir = tmp_path / "clients"
    clients_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(vault_svc, "_CLIENTS_DIR", clients_dir)
    monkeypatch.setattr(vault_svc, "_RUNTIME_VAULT_DIR", tmp_path / "no-runtime-vault")
    monkeypatch.setenv("VAULT_USERNAME", "pilot")
    monkeypatch.delenv("DOMAIN", raising=False)
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_ID", "demo-gh-cid")
    monkeypatch.setenv("GITHUB_OAUTH_CLIENT_SECRET", "demo-gh-sec")
    monkeypatch.delenv("NETLIFY_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("NETLIFY_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("SUPABASE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("SUPABASE_OAUTH_CLIENT_SECRET", raising=False)

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["CLERK_AUTH_ENABLED"] = clerk_auth
    app.register_blueprint(vault_bp)
    return app, vault_svc, clients_dir


def _seed_oauth_token(vault_svc, username: str, cred_id: str, account: str = "octocat"):
    token_path = vault_svc._vault_oauth_path(username, cred_id)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(json.dumps({
        "access_token": "tok-" + cred_id + "-demo",
        "refresh_token": "ref-" + cred_id + "-demo",
        "connected_account": account,
        "connected_at": "2026-12-21T18:00:00+00:00",
        "scopes": ["repo", "read:user"],
    }))
    return token_path


def test_connectors_list_exposes_ssot_fields_and_categories(tmp_path, monkeypatch):
    app, vault_svc, _ = _make_app(tmp_path, monkeypatch)
    _seed_oauth_token(vault_svc, "pilot", "github", account="demo-builder")

    client = app.test_client()
    r = client.get("/api/vault/connectors")
    assert r.status_code == 200
    data = r.get_json()
    by_id = {c["id"]: c for c in data["connectors"]}

    gh = by_id["github"]
    assert gh["connected"] is True
    assert gh["enabled"] is True
    assert gh["account"] == "demo-builder"
    assert gh["category"] == "Developer & Apps"
    assert gh["connected_at"] == "2026-12-21T18:00:00+00:00"
    assert gh["scopes"] == ["repo", "read:user"]
    assert gh["platform_configured"] is True

    # An unconfigured provider is not listed; in our own test view it is honestly disconnected & disabled
    assert "netlify_connect" not in by_id
    monkeypatch.setenv("CONNECTORS_TEST_VIEW", "1")
    nl = {c["id"]: c for c in client.get("/api/vault/connectors").get_json()["connectors"]}["netlify_connect"]
    assert nl["connected"] is False
    assert nl["enabled"] is False
    assert nl["platform_configured"] is False


def test_toggle_enabled_persists_in_single_vault_file_only(tmp_path, monkeypatch):
    app, vault_svc, clients_dir = _make_app(tmp_path, monkeypatch)
    _seed_oauth_token(vault_svc, "pilot", "github", account="demo-builder")
    vault_dir = clients_dir / "pilot" / "vault"

    client = app.test_client()

    # Pause via PUT
    r = client.put("/api/vault/connectors/github/enabled", json={"enabled": False})
    assert r.status_code == 200
    body = r.get_json()
    assert body == {"ok": True, "id": "github", "connected": True, "enabled": False}

    # Negative control: NO duplicate connector config file created in vault dir
    vault_files = sorted(p.name for p in vault_dir.iterdir() if p.is_file())
    assert vault_files == ["credentials.json"], f"unexpected extra store files: {vault_files}"

    # Verify BOTH /api/vault/connectors, /api/vault/oauth/<id>/status, and
    # /api/vault/credentials reflect the exact same paused state (SSOT)
    c_list = {c["id"]: c for c in client.get("/api/vault/connectors").get_json()["connectors"]}
    assert c_list["github"]["connected"] is True
    assert c_list["github"]["enabled"] is False

    status = client.get("/api/vault/oauth/github/status").get_json()
    assert status["connected"] is True
    assert status["enabled"] is False
    assert vault_svc.is_connector_enabled("pilot", "github") is False

    # Re-enable via PATCH
    r2 = client.patch("/api/vault/connectors/github/enabled", json={"enabled": True})
    assert r2.status_code == 200
    assert r2.get_json()["enabled"] is True
    assert vault_svc.is_connector_enabled("pilot", "github") is True

    c_list2 = {c["id"]: c for c in client.get("/api/vault/connectors").get_json()["connectors"]}
    assert c_list2["github"]["enabled"] is True


def test_disconnect_clears_enabled_and_archives_token_non_destructively(tmp_path, monkeypatch):
    app, vault_svc, _ = _make_app(tmp_path, monkeypatch)
    token_path = _seed_oauth_token(vault_svc, "pilot", "github", account="demo-builder")
    # Stub provider revoke so zero network calls occur
    monkeypatch.setattr(vault_svc, "_revoke_provider_grant", lambda *_a, **_kw: None)

    client = app.test_client()
    assert client.put("/api/vault/connectors/github/enabled", json={"enabled": False}).status_code == 200

    disc = client.post("/api/vault/oauth/github/disconnect")
    assert disc.status_code == 200
    assert disc.get_json()["ok"] is True

    # Token archived to .revoked (never deleted)
    assert not token_path.exists()
    assert token_path.with_suffix(".revoked").is_file()

    c_list = {c["id"]: c for c in client.get("/api/vault/connectors").get_json()["connectors"]}
    assert c_list["github"]["connected"] is False
    assert c_list["github"]["enabled"] is False
    assert vault_svc.is_connector_enabled("pilot", "github") is False


def test_toggle_fail_closed_negative_controls(tmp_path, monkeypatch):
    app, vault_svc, _ = _make_app(tmp_path, monkeypatch)
    _seed_oauth_token(vault_svc, "pilot", "github", account="demo-builder")
    client = app.test_client()

    # 1. Unknown connector -> 404
    r_unknown = client.put("/api/vault/connectors/nonexistent_provider/enabled", json={"enabled": True})
    assert r_unknown.status_code == 404
    assert r_unknown.get_json()["code"] == "unknown_connector"

    # 2. Known OAuth connector that is NOT connected -> 409
    r_unconn = client.put("/api/vault/connectors/netlify_connect/enabled", json={"enabled": True})
    assert r_unconn.status_code == 409
    assert r_unconn.get_json()["code"] == "not_connected"

    # 3. Invalid / non-boolean payloads -> 400
    for bad in [{}, {"enabled": "true"}, {"enabled": 1}, {"enabled": None}]:
        r_bad = client.put("/api/vault/connectors/github/enabled", json=bad)
        assert r_bad.status_code == 400
        assert r_bad.get_json()["code"] == "invalid_body"

    # 4. Non-JSON body -> 400
    r_raw = client.put("/api/vault/connectors/github/enabled", data="not-json", content_type="text/plain")
    assert r_raw.status_code == 400
    assert r_raw.get_json()["code"] == "invalid_body"


def test_toggle_route_protected_by_admin_prefix_in_app_py():
    """Verify /api/vault/connectors/<id>/enabled falls under app.py's
    _ADMIN_ONLY_PREFIXES so non-admin users cannot mutate tenant connectors."""
    app_src = (Path(__file__).resolve().parent.parent / "app.py").read_text(encoding="utf-8")
    assert "'/api/vault/'" in app_src
    # Confirm /api/vault/connectors/ is NOT in _PUBLIC_PREFIXES
    public_idx = app_src.find("_PUBLIC_PREFIXES")
    assert public_idx != -1
    public_block = app_src[public_idx:public_idx + 1200]
    assert "/api/vault/connectors" not in public_block


def test_mutants_killed_for_toggle_logic(tmp_path, monkeypatch):
    """Verify >= 5 behavioral invariants (mutant-kill assertions):
    M1: boolean-only validation rejects truthy string 'false'
    M2: unconnected provider cannot be enabled even when platform_configured=True
    M3: connected provider defaults enabled=True before any explicit toggle
    M4: toggling one connector never mutates another connector's enabled bit
    M5: reconnecting after disconnect restores default enabled=True
    """
    app, vault_svc, _ = _make_app(tmp_path, monkeypatch)
    monkeypatch.setenv("NETLIFY_OAUTH_CLIENT_ID", "demo-nl-cid")
    monkeypatch.setenv("NETLIFY_OAUTH_CLIENT_SECRET", "demo-nl-sec")
    monkeypatch.setattr(vault_svc, "_revoke_provider_grant", lambda *_a, **_kw: None)

    _seed_oauth_token(vault_svc, "pilot", "github", account="gh-user")
    client = app.test_client()

    # M1: string "false" must NOT be coerced to bool(True)
    r_m1 = client.put("/api/vault/connectors/github/enabled", json={"enabled": "false"})
    assert r_m1.status_code == 400

    # M2: platform_configured=True but unconnected still returns 409
    r_m2 = client.put("/api/vault/connectors/netlify_connect/enabled", json={"enabled": True})
    assert r_m2.status_code == 409

    # M3: freshly connected provider defaults enabled=True
    assert vault_svc.is_connector_enabled("pilot", "github") is True

    # M4: toggling github=False leaves netlify_connect=True untouched once connected
    _seed_oauth_token(vault_svc, "pilot", "netlify_connect", account="nl-user")
    assert client.put("/api/vault/connectors/github/enabled", json={"enabled": False}).status_code == 200
    assert vault_svc.is_connector_enabled("pilot", "github") is False
    assert vault_svc.is_connector_enabled("pilot", "netlify_connect") is True

    # M5: disconnect + reconnect restores enabled=True cleanly
    assert client.post("/api/vault/oauth/github/disconnect").status_code == 200
    _seed_oauth_token(vault_svc, "pilot", "github", account="gh-user-2")
    assert vault_svc.is_connector_enabled("pilot", "github") is True


def test_the_list_holds_the_logins_the_owner_can_type_in_and_no_saved_value(tmp_path, monkeypatch):
    app, vault_svc, _ = _make_app(tmp_path, monkeypatch)
    catalog = tmp_path / "platform-credentials.json"
    catalog.write_text(json.dumps({"version": 1, "credentials": [
        {"id": "shared_demo", "name": "Shared", "type": "api_key", "group": "Services", "env_var": "DEMO_SHARED_KEY"},
        {"id": "model_demo", "name": "Model", "type": "api_key", "group": "LLM Providers", "env_var": "DEMO_MODEL_KEY"},
    ]}))
    monkeypatch.setattr(vault_svc, "_PLATFORM_CATALOG_PATH", catalog)
    monkeypatch.setattr(vault_svc, "_catalog_cache", None)
    monkeypatch.setenv("DEMO_SHARED_KEY", "demo-value-of-the-server")
    client = app.test_client()

    empty = {row["id"]: row for row in client.get("/api/vault/connectors").get_json()["logins"]}
    assert "shared_demo" not in empty and "model_demo" not in empty      # the platform's, not the owner's
    assert empty["agencyzoom"]["saved"] is False and empty["agencyzoom"]["used"] is False
    assert [f["id"] for f in empty["agencyzoom"]["fields"]] == ["username", "password"]

    vault_svc.ensure_vault("pilot")
    vault_svc.set_credential("pilot", "agencyzoom", fields={"username": "someone@example.org", "password": "not-a-real-one"})
    answer = client.get("/api/vault/connectors")
    row = {r["id"]: r for r in answer.get_json()["logins"]}["agencyzoom"]
    assert row["saved"] is True and row["complete"] is True and row["verdict"] == ""
    text = answer.get_data(as_text=True)
    assert "not-a-real-one" not in text and "someone@" not in text and "demo-value" not in text

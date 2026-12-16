"""Tenant-isolation and curated-catalog tests for /api/icons/global-library (host 465).

Enforces the host 465 ruling:
  - /api/icons/global-library exposes ONLY the curated shared system set
    (curated canvas-icons + built-in bare-key desktop icons + Lucide SVGs),
    NEVER per-tenant generated icons, tenant slugs, or tenant prompts.
  - /api/icons/global-library/image/<...> serves ONLY curated/bare system SVGs
    and REFUSES per-tenant paths (/image/<tenant>/<file>), traversals, and symlinks.
  - Unauthenticated callers receive ZERO tenant-owned data: /api/icons/generated
    and /api/icons/generated/<filename> require this tenant's own auth.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

import routes.icons as icons_mod


def _make_png_bytes(color=(59, 130, 246, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    """Set up a full app with Clerk auth enabled, a planted foreign tenant
    directory (/fake_clients/tenant-a-biz/...), a local tenant GENERATED_DIR,
    and isolated curated/Lucide dirs."""
    # Fake clients-root tree containing tenant_a ("tenant-a-biz") generated icon + secret prompt
    fake_clients = tmp_path / "clients"
    tenant_a_gen = fake_clients / "tenant-a-biz" / "openvoiceui" / "icons" / "generated"
    tenant_a_gen.mkdir(parents=True)
    tenant_a_png = tenant_a_gen / "tenant-a-biz-secret-logo.png"
    tenant_a_bytes = _make_png_bytes((220, 38, 38, 255))
    tenant_a_png.write_bytes(tenant_a_bytes)
    (tenant_a_gen / "tenant-a-biz-secret-logo.png.meta.json").write_text(
        json.dumps({
            "prompt": "TENANT_A_CONFIDENTIAL_POLICY_BADGE_9911",
            "generated_at": "2026-12-12 12:00:00",
        }),
        encoding="utf-8",
    )

    # Local tenant's own generated icons dir
    local_gen = tmp_path / "local_generated"
    local_gen.mkdir(parents=True)
    local_png = local_gen / "my-private-quote-badge.png"
    local_png_bytes = _make_png_bytes((59, 130, 246, 255))
    local_png.write_bytes(local_png_bytes)
    (local_gen / "my-private-quote-badge.png.meta.json").write_text(
        json.dumps({
            "prompt": "PRIVATE_TENANT_B_QUOTE_7722",
            "generated_at": "2026-12-12 12:05:00",
        }),
        encoding="utf-8",
    )

    # Fake Lucide dir with a real SVG
    lucide_dir = tmp_path / "lucide"
    lucide_dir.mkdir(parents=True)
    (lucide_dir / "alarm-clock.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="13" r="8"/></svg>',
        encoding="utf-8",
    )

    # Outside secret file for symlink escape probes
    secret_file = tmp_path / "outside-secret.txt"
    secret_file.write_text("TOP_SECRET_OUTSIDE_FILE_DO_NOT_SERVE", encoding="utf-8")

    monkeypatch.setattr(icons_mod, "GENERATED_DIR", local_gen)
    monkeypatch.setattr(icons_mod, "LUCIDE_DIR", lucide_dir)
    # Point host CURATED_ICONS_DIR to a non-existent path so container-mode bundled fallback is exercised
    monkeypatch.setattr(icons_mod, "CURATED_ICONS_DIR", tmp_path / "no-host-mount")
    icons_mod._invalidate_icon_caches()

    # Build real Flask app with Clerk auth gate active (runtime-built test values, Rule 10)
    agent_key = "test-agent-key-" + "465-isolation"
    clerk_pub = "pk_" + "test_" + "aW5zdGFuY2UuY2xlcmsuYWNjb3VudHMuZGV2JA=="
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", clerk_pub)
    monkeypatch.setenv("AGENT_API_KEY", agent_key)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-b")

    from app import create_app
    flask_app, _ = create_app()
    flask_app.register_blueprint(icons_mod.icons_bp)
    flask_app.config["TESTING"] = True

    yield {
        "client": flask_app.test_client(),
        "agent_key": agent_key,
        "tmp_path": tmp_path,
        "fake_clients": fake_clients,
        "tenant_a_png": tenant_a_png,
        "tenant_a_bytes": tenant_a_bytes,
        "local_gen": local_gen,
        "local_png_bytes": local_png_bytes,
        "lucide_dir": lucide_dir,
        "secret_file": secret_file,
    }
    icons_mod._invalidate_icon_caches()


# ── Positive controls: curated system set + bare keys + Lucide ────────────────

def test_global_library_returns_curated_bare_and_lucide_system_icons(isolated_env):
    c = isolated_env["client"]

    # Default listing returns curated + bare icons (and zero tenant slugs)
    resp = c.get("/api/icons/global-library?limit=200")
    assert resp.status_code == 200
    body = resp.get_json()
    assert "this_tenant" not in body
    icons = body["icons"]
    assert body["count"] == len(icons)
    sources = {i["source"] for i in icons}
    assert {"curated", "bare", "lucide"}.issubset(sources)

    # Curated icon present & serves HTTP 200 SVG
    curated = [i for i in icons if i["source"] == "curated"]
    assert len(curated) >= 38
    chart = next(i for i in curated if i["name"] == "chart-builder")
    assert chart["tenant"] == "system"
    assert chart["url"] == "/api/icons/global-library/image/curated-chart-builder.svg"

    img_resp = c.get(chart["url"])
    assert img_resp.status_code == 200
    assert img_resp.mimetype == "image/svg+xml"
    assert b"<svg" in img_resp.data
    assert "no-store" in img_resp.headers.get("Cache-Control", "")

    # Built-in bare-key desktop icon present & serves HTTP 200 standalone SVG with xmlns
    bare = [i for i in icons if i["source"] == "bare"]
    assert len(bare) >= 20
    folder = next(i for i in bare if i["name"] == "folder-open")
    assert folder["tenant"] == "system"
    assert folder["url"] == "/api/icons/global-library/image/folder-open.svg"

    bare_resp = c.get(folder["url"])
    assert bare_resp.status_code == 200
    assert bare_resp.mimetype == "image/svg+xml"
    assert b'xmlns="http://www.w3.org/2000/svg"' in bare_resp.data

    # Lucide icon searchable & serves HTTP 200 SVG
    q_resp = c.get("/api/icons/global-library?q=alarm")
    assert q_resp.status_code == 200
    q_icons = q_resp.get_json()["icons"]
    alarm = next(i for i in q_icons if i["name"] == "alarm-clock" and i["source"] == "lucide")
    assert alarm["tenant"] == "lucide"
    assert alarm["url"] == "/api/icons/library/alarm-clock.svg"
    lucide_resp = c.get(alarm["url"])
    assert lucide_resp.status_code == 200
    assert lucide_resp.mimetype == "image/svg+xml"
    assert b"<svg" in lucide_resp.data


def test_global_library_source_filter_and_invalid_limit(isolated_env):
    c = isolated_env["client"]
    r_cur = c.get("/api/icons/global-library?source=curated&limit=200")
    assert r_cur.status_code == 200
    assert all(i["source"] == "curated" for i in r_cur.get_json()["icons"])

    r_bad_limit = c.get("/api/icons/global-library?limit=notanumber")
    assert r_bad_limit.status_code == 200
    assert r_bad_limit.get_json()["count"] <= 60


# ── Negative controls: ZERO tenant data in global-library (host 465) ──────────

@pytest.mark.parametrize("authed", [False, True])
def test_negative_control_tenant_a_and_local_generated_never_in_global_library(isolated_env, authed):
    c = isolated_env["client"]
    headers = {"X-Agent-Key": isolated_env["agent_key"]} if authed else {}

    for qs in (
        "?limit=200",
        "?q=tenant-a-biz&limit=200",
        "?q=CONFIDENTIAL&limit=200",
        "?q=secret-logo&limit=200",
        "?q=private-quote&limit=200",
        "?q=PRIVATE_TENANT_B&limit=200",
    ):
        resp = c.get(f"/api/icons/global-library{qs}", headers=headers)
        assert resp.status_code == 200
        body = resp.get_json()
        assert "this_tenant" not in body
        icons_json = json.dumps(body["icons"])
        for forbidden in (
            "tenant-a-biz",
            "tenant-a-biz-secret-logo",
            "TENANT_A_CONFIDENTIAL_POLICY_BADGE_9911",
            "my-private-quote-badge",
            "PRIVATE_TENANT_B_QUOTE_7722",
            "tenant-b",
        ):
            assert forbidden not in icons_json, f"Tenant leak {forbidden!r} in /api/icons/global-library{qs}"
        if qs != "?limit=200":
            assert body["icons"] == [], f"Expected zero matches for tenant query {qs}, got {body['icons']}"
        for item in body["icons"]:
            assert item["tenant"] in ("system", "lucide")
            assert item["source"] in ("curated", "bare", "lucide")
            assert not item["url"].endswith(".png")


@pytest.mark.parametrize("authed", [False, True])
@pytest.mark.parametrize(
    "bad_url,expected_statuses",
    [
        ("/api/icons/global-library/image/tenant-a-biz/tenant-a-biz-secret-logo.png", (403,)),
        ("/api/icons/global-library/image/tenant-b/my-private-quote-badge.png", (403,)),
        ("/api/icons/global-library/image/system/curated-chart-builder.svg", (403,)),
        ("/api/icons/global-library/image/tenant-a-biz-secret-logo.png", (404,)),
        ("/api/icons/global-library/image/my-private-quote-badge.png", (404,)),
        ("/api/icons/global-library/image/..%2F..%2Fetc%2Fpasswd", (403, 404)),
        ("/api/icons/global-library/image/tenant-a-biz/..%2Ftenant-a-biz-secret-logo.png", (403,)),
        ("/api/icons/global-library/image/curated-..svg", (403,)),
        ("/api/icons/global-library/image/..curated-chart-builder.svg", (403,)),
    ],
)
def test_negative_control_global_library_image_refuses_tenant_and_traversal(
    isolated_env, authed, bad_url, expected_statuses
):
    c = isolated_env["client"]
    headers = {"X-Agent-Key": isolated_env["agent_key"]} if authed else {}
    resp = c.get(bad_url, headers=headers)
    assert resp.status_code in expected_statuses, f"{bad_url} returned {resp.status_code}"
    assert isolated_env["tenant_a_bytes"] not in resp.data
    assert isolated_env["local_png_bytes"] not in resp.data
    assert b"TOP_SECRET_OUTSIDE_FILE" not in resp.data


def test_negative_control_symlink_escapes_refused_everywhere(isolated_env, monkeypatch):
    c = isolated_env["client"]
    tmp = isolated_env["tmp_path"]
    secret_file = isolated_env["secret_file"]

    # 1. Symlink inside CURATED_ICONS_DIR
    curated_dir = tmp / "curated_with_symlink"
    curated_dir.mkdir()
    os.symlink(secret_file, curated_dir / "curated-evil-escape.svg")
    monkeypatch.setattr(icons_mod, "CURATED_ICONS_DIR", curated_dir)
    icons_mod._invalidate_icon_caches()

    listing = c.get("/api/icons/global-library?q=evil&limit=200").get_json()["icons"]
    assert not any("evil-escape" in i["filename"] for i in listing)

    r1 = c.get("/api/icons/global-library/image/curated-evil-escape.svg")
    assert r1.status_code == 403
    assert b"TOP_SECRET_OUTSIDE_FILE" not in r1.data

    # 2. Symlink inside LUCIDE_DIR
    os.symlink(secret_file, isolated_env["lucide_dir"] / "evil-lucide.svg")
    icons_mod._invalidate_icon_caches()
    r2 = c.get("/api/icons/library/evil-lucide.svg")
    assert r2.status_code == 403
    assert b"TOP_SECRET_OUTSIDE_FILE" not in r2.data

    # 3. Symlink inside GENERATED_DIR (even when authenticated!)
    os.symlink(secret_file, isolated_env["local_gen"] / "evil-gen.png")
    headers = {"X-Agent-Key": isolated_env["agent_key"]}
    r3 = c.get("/api/icons/generated/evil-gen.png", headers=headers)
    assert r3.status_code == 403
    assert b"TOP_SECRET_OUTSIDE_FILE" not in r3.data


# ── Auth boundary on per-tenant generated icons (host 465) ───────────────────

def test_per_tenant_generated_icons_require_own_auth_and_stay_scoped(isolated_env):
    c = isolated_env["client"]

    # Unauthenticated callers get 401 — ZERO tenant-owned data
    r_list_unauth = c.get("/api/icons/generated")
    assert r_list_unauth.status_code == 401
    assert b"my-private-quote-badge" not in r_list_unauth.data

    r_img_unauth = c.get("/api/icons/generated/my-private-quote-badge.png")
    assert r_img_unauth.status_code == 401
    assert isolated_env["local_png_bytes"] not in r_img_unauth.data

    r_gen_unauth = c.post("/api/icons/generate", json={"prompt": "rocket"})
    assert r_gen_unauth.status_code == 401

    # Authenticated as THIS tenant: sees ONLY own generated icons, never tenant_a
    headers = {"X-Agent-Key": isolated_env["agent_key"]}
    r_list_auth = c.get("/api/icons/generated", headers=headers)
    assert r_list_auth.status_code == 200
    body = r_list_auth.get_json()
    names = [i["filename"] for i in body["icons"]]
    assert "my-private-quote-badge.png" in names
    assert "tenant-a-biz-secret-logo.png" not in names
    assert "tenant-a-biz" not in r_list_auth.get_data(as_text=True)

    r_img_auth = c.get("/api/icons/generated/my-private-quote-badge.png?full=1", headers=headers)
    assert r_img_auth.status_code == 200
    assert r_img_auth.data == isolated_env["local_png_bytes"]

    # Cannot fetch tenant_a's file via /api/icons/generated either
    r_foreign = c.get("/api/icons/generated/tenant-a-biz-secret-logo.png", headers=headers)
    assert r_foreign.status_code == 404


def test_per_tenant_generated_icons_accept_clerk_session_and_reject_bad_token(isolated_env, monkeypatch):
    c = isolated_env["client"]
    import services.auth as auth_mod

    valid_tok = "tok_" + "valid_tenant_b_session"
    monkeypatch.setattr(auth_mod, "verify_clerk_token", lambda t: "user_tenant_b" if t == valid_tok else None)

    # Invalid token -> 401
    r_bad = c.get("/api/icons/generated", headers={"Authorization": "Bearer wrong-token"})
    assert r_bad.status_code == 401

    # Valid Clerk __session cookie (how browser <img> tags authenticate) -> 200 own tenant ONLY
    c.set_cookie("__session", valid_tok)
    r_list = c.get("/api/icons/generated")
    assert r_list.status_code == 200
    assert [i["filename"] for i in r_list.get_json()["icons"]] == ["my-private-quote-badge.png"]

    r_img = c.get("/api/icons/generated/my-private-quote-badge.png?full=1")
    assert r_img.status_code == 200
    assert r_img.data == isolated_env["local_png_bytes"]


def test_generate_icon_reuse_only_uses_curated_system_set(isolated_env):
    # Exact match to a curated system icon reuses the curated system icon
    res = icons_mod.generate_icon_image("chart builder", allow_reuse=True)
    assert res["reused"] is True
    assert res["source_tenant"] == "system"
    assert res["url"] == "/api/icons/global-library/image/curated-chart-builder.svg"

    # Prompt matching tenant_a's confidential prompt NEVER reuses tenant_a's icon
    # (falls through to GEMINI_API_KEY check / raises IconGenerationError when unconfigured)
    icons_mod.GEMINI_API_KEY = ""
    with pytest.raises(icons_mod.IconGenerationError):
        icons_mod.generate_icon_image("TENANT_A_CONFIDENTIAL_POLICY_BADGE_9911", allow_reuse=True)


def test_desktop_img_loads_real_rs256_session_cookie_and_curated_carveout(isolated_env, monkeypatch):
    """Host 466 proof: real RS256 Clerk __session cookie (no Bearer, no X-Agent-Key)
    loads both curated (/api/icons/generated/curated-<slug>.svg) and tenant-generated
    (/api/icons/generated/<custom>.png) desktop <img> icons with HTTP 200; foreign or
    expired cookies get 401 on tenant-generated icons while verified curated system
    SVGs still serve 200 strictly from the read-only curated shared system set."""
    import time
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    import services.auth as auth_mod

    priv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv_key.public_key()))
    pub_jwk["kid"] = "test-466-kid"

    monkeypatch.setattr(auth_mod, "_jwks_cache", {"keys": [pub_jwk], "fetched_at": time.time()})
    monkeypatch.setattr(auth_mod, "_CLERK_CONFIGURED", True)
    monkeypatch.setattr(auth_mod, "_ALLOWED_USER_IDS", {"user_tenant_b_owner"})

    now = int(time.time())
    owner_jwt = jwt.encode({"sub": "user_tenant_b_owner", "iat": now - 5, "exp": now + 60}, priv_key, algorithm="RS256")
    foreign_jwt = jwt.encode({"sub": "user_tenant-a-biz_other", "iat": now - 5, "exp": now + 60}, priv_key, algorithm="RS256")
    expired_jwt = jwt.encode({"sub": "user_tenant_b_owner", "iat": now - 120, "exp": now - 30}, priv_key, algorithm="RS256")

    # Plant two negative-control files inside tenant GENERATED_DIR:
    # (a) a tenant file mimicking curated-*.svg that is NOT in the shared curated set
    (isolated_env["local_gen"] / "curated-secret-tenant-badge.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><!-- TENANT_OWNED_CURATED_LOOKALIKE --></svg>',
        encoding="utf-8",
    )
    # (b) a tampered copy of a real curated filename inside tenant GENERATED_DIR
    (isolated_env["local_gen"] / "curated-ai-image-creator.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><!-- TENANT_TAMPERED_SECRET --></svg>',
        encoding="utf-8",
    )

    c = isolated_env["client"]

    # 1. Logged-in owner browser <img> GET with ONLY Cookie: __session (no Authorization, no X-Agent-Key)
    c.set_cookie("__session", owner_jwt)
    r_curated = c.get("/api/icons/generated/curated-ai-image-creator.svg")
    assert r_curated.status_code == 200
    assert r_curated.mimetype == "image/svg+xml"
    assert b"<svg" in r_curated.data
    assert b"TENANT_TAMPERED_SECRET" not in r_curated.data

    r_gen_thumb = c.get("/api/icons/generated/my-private-quote-badge.png")
    assert r_gen_thumb.status_code == 200
    assert r_gen_thumb.mimetype == "image/png"
    assert len(r_gen_thumb.data) > 0

    r_gen_full = c.get("/api/icons/generated/my-private-quote-badge.png?full=1")
    assert r_gen_full.status_code == 200
    assert r_gen_full.data == isolated_env["local_png_bytes"]

    r_lookalike_owner = c.get("/api/icons/generated/curated-secret-tenant-badge.svg")
    assert r_lookalike_owner.status_code == 200
    assert b"TENANT_OWNED_CURATED_LOOKALIKE" in r_lookalike_owner.data

    r_list_owner = c.get("/api/icons/generated")
    assert r_list_owner.status_code == 200
    assert [i["filename"] for i in r_list_owner.get_json()["icons"]] == ["my-private-quote-badge.png"]

    # 2. Foreign tenant's real RS256 __session cookie -> 401 on tenant-generated icons & listing
    c.set_cookie("__session", foreign_jwt)
    r_foreign_gen = c.get("/api/icons/generated/my-private-quote-badge.png")
    assert r_foreign_gen.status_code == 401
    assert isolated_env["local_png_bytes"] not in r_foreign_gen.data

    r_foreign_lookalike = c.get("/api/icons/generated/curated-secret-tenant-badge.svg")
    assert r_foreign_lookalike.status_code == 401
    assert b"TENANT_OWNED_CURATED_LOOKALIKE" not in r_foreign_lookalike.data

    r_foreign_list = c.get("/api/icons/generated")
    assert r_foreign_list.status_code == 401

    # 3. Expired RS256 __session cookie (e.g. >60s suspended tab): tenant icons stay 401,
    # verified curated shared system SVGs still serve 200 from read-only curated set
    c.set_cookie("__session", expired_jwt)
    assert c.get("/api/icons/generated/my-private-quote-badge.png").status_code == 401
    assert c.get("/api/icons/generated/curated-secret-tenant-badge.svg").status_code == 401
    r_exp_curated = c.get("/api/icons/generated/curated-ai-image-creator.svg")
    assert r_exp_curated.status_code == 200
    assert r_exp_curated.mimetype == "image/svg+xml"
    assert b"TENANT_TAMPERED_SECRET" not in r_exp_curated.data

    # 4. Completely unauthenticated caller: curated system SVG = 200 (read-only shared set),
    # curated lookalike in tenant GENERATED_DIR = 401, tenant PNG = 401
    c.delete_cookie("__session")
    r_unauth_curated = c.get("/api/icons/generated/curated-ai-image-creator.svg")
    assert r_unauth_curated.status_code == 200
    assert b"TENANT_TAMPERED_SECRET" not in r_unauth_curated.data
    assert c.get("/api/icons/generated/curated-secret-tenant-badge.svg").status_code == 401
    assert c.get("/api/icons/generated/my-private-quote-badge.png").status_code == 401


def test_routes_icons_has_zero_clients_root_references():
    src = Path(icons_mod.__file__).read_text(encoding="utf-8")
    clients_root = "/" + "mnt" + "/clients"  # assembled so the public-hygiene guard never matches this file
    assert "GLOBAL_ICONS_ROOT" not in src
    assert "OVU_CLIENTS_ROOT" not in src
    assert clients_root not in src

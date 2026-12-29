"""
Signed-in viewers are not held to the default limit for /uploads/ downloads.

All /uploads/ files share one limit per address. A 3D room loads dozens of pictures and models from there, so
its own signed-in owner got "429 Too Many Requests". Anonymous callers, resized previews and wrong or
out-of-date cookies keep the limit.
"""
import pytest

LIMIT = 5
BURST = LIMIT * 4


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import routes.static_files as sf
    root = tmp_path / "uploads"
    (root / "room").mkdir(parents=True)
    (root / "room" / "wood.ktx2").write_bytes(b"texture")
    monkeypatch.setattr(sf, "UPLOADS_DIR", root)
    monkeypatch.setattr(sf, "_chunk_key", lambda: b"k" * 64)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")
    monkeypatch.setenv("RATELIMIT_DEFAULT", f"{LIMIT}/minute")
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "static_files" not in app.blueprints:
        app.register_blueprint(sf.static_files_bp)
    return app.test_client()


def _as(monkeypatch, user):
    import services.auth as auth
    monkeypatch.setattr(auth, "get_token_from_request", lambda: "tok" if user else None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: user)


def _codes(client, path="/uploads/room/wood.ktx2"):
    return [client.get(path).status_code for _ in range(BURST)]


def _cookie(client, value):
    import routes.static_files as sf
    client.set_cookie(sf.UPLOAD_ASSET_COOKIE, value, path="/uploads/")


def test_signed_in_viewer_is_not_limited(client, monkeypatch):
    _as(monkeypatch, "user_owner")
    assert _codes(client) == [200] * BURST


def test_page_grant_cookie_is_enough_after_the_session_ran_out(client, monkeypatch):
    import routes.static_files as sf
    _as(monkeypatch, None)
    _cookie(client, sf.mint_upload_asset_grant())
    assert _codes(client) == [200] * BURST


def test_anonymous_viewer_keeps_the_limit(client, monkeypatch):
    _as(monkeypatch, None)
    assert _codes(client)[LIMIT:] == [429] * (BURST - LIMIT)


@pytest.mark.parametrize("kind", ["forged", "expired", "other-tenant"])
def test_a_cookie_that_is_not_valid_keeps_the_limit(client, monkeypatch, kind):
    import routes.static_files as sf
    _as(monkeypatch, None)
    if kind == "expired":
        with monkeypatch.context() as m:
            m.setattr(sf, "upload_asset_grant_ttl_s", lambda: -60)
            value = sf.mint_upload_asset_grant()
    elif kind == "other-tenant":
        monkeypatch.setenv("JAMBOT_TENANT", "tenant-b")
        value = sf.mint_upload_asset_grant()
        monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")
    else:
        value = sf.mint_upload_asset_grant()[:-4] + "0000"
    _cookie(client, value)
    assert 429 in _codes(client)[LIMIT:]


def test_resized_previews_and_other_routes_keep_the_limit(client, monkeypatch):
    _as(monkeypatch, "user_owner")
    assert 429 in _codes(client, "/uploads/room/wood.ktx2?w=320")
    assert 429 in _codes(client, "/api/uploads")

"""
SEC-062: an owner's media grant must survive a container recreate.

Measured 2026-12-19 (SEC-062 enforce watch, 24 h): 18 owner-browser 401s on /uploads/*, reason session-expired,
every one with the owner-media cookie PRESENT but `invalid` (not absent) and the Clerk __session expired. The grant
signing key lived in a file in the container's writable layer, so a recreate (a fleet roll) minted a new key and every
cookie already in a browser stopped verifying until the page was reloaded. The key now derives from UPLOADS_SIGNING_KEY,
which comes from the compose env and outlives the container.
"""
import pytest

SIGNING = "s" * 40


def _container(monkeypatch, tmp_path, name, signing=SIGNING):
    """A fresh container: its own empty writable-layer private dir, same compose env."""
    import services.private_dir as pd
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    monkeypatch.setattr(pd, "private_path", lambda n: d / n)
    if signing is None:
        monkeypatch.delenv("UPLOADS_SIGNING_KEY", raising=False)
    else:
        monkeypatch.setenv("UPLOADS_SIGNING_KEY", signing)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")


def _state_of(sf, app, cookie):
    with app.test_request_context("/uploads/x.jpg", headers={"Cookie": f"{sf.UPLOAD_ASSET_COOKIE}={cookie}"} if cookie else {}):
        return sf._upload_asset_cookie_state()


@pytest.fixture()
def app():
    from flask import Flask
    return Flask(__name__)


def test_positive_grant_minted_before_a_recreate_still_verifies_after(monkeypatch, tmp_path, app):
    import routes.static_files as sf
    _container(monkeypatch, tmp_path, "layer-1")
    grant = sf.mint_upload_asset_grant()
    assert _state_of(sf, app, grant) == "ok"
    _container(monkeypatch, tmp_path, "layer-2")          # recreate: new writable layer, same env
    assert _state_of(sf, app, grant) == "ok"


def test_negative_the_old_file_key_is_what_broke_it(monkeypatch, tmp_path, app):
    """Without UPLOADS_SIGNING_KEY the fallback file key is per-layer: the measured `invalid` state."""
    import routes.static_files as sf
    _container(monkeypatch, tmp_path, "layer-1", signing=None)
    grant = sf.mint_upload_asset_grant()
    _container(monkeypatch, tmp_path, "layer-2", signing=None)
    assert _state_of(sf, app, grant) == "invalid"


def test_negative_a_grant_from_another_key_or_tenant_or_nothing_never_verifies(monkeypatch, tmp_path, app):
    import routes.static_files as sf
    _container(monkeypatch, tmp_path, "a")
    grant = sf.mint_upload_asset_grant()
    _container(monkeypatch, tmp_path, "b", signing="t" * 40)       # other instance key
    assert _state_of(sf, app, grant) == "invalid"
    _container(monkeypatch, tmp_path, "c")
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-b")                # other tenant
    assert _state_of(sf, app, grant) == "invalid"
    assert _state_of(sf, app, None) == "absent"
    assert _state_of(sf, app, "u1.9999999999.0000000000000000." + "0" * 64) == "invalid"


def test_grant_key_is_not_the_signed_link_key(monkeypatch, tmp_path):
    import routes.static_files as sf
    _container(monkeypatch, tmp_path, "a")
    assert sf._chunk_key() != SIGNING.encode()
    assert SIGNING.encode() not in sf._chunk_key()


def test_short_signing_key_falls_back_to_the_file_key(monkeypatch, tmp_path):
    import routes.static_files as sf
    _container(monkeypatch, tmp_path, "a", signing="short")
    k = sf._chunk_key()
    assert len(k) >= 32 and (tmp_path / "a" / "upload-grant.key").exists()

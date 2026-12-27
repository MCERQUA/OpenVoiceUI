"""
POST /api/upload takes a credential (services/upload_gate.py).

It asks for a session, an agent key or an upload grant (also the grant as a cookie that a served page
sets). Without one an upload has small limits, and UPLOAD_POST_AUTH decides between log and enforce.
"""
import errno
import io
import json
import shutil
import subprocess
from collections import namedtuple
from pathlib import Path

import pytest

from services import upload_gate as gate

DU = namedtuple("DU", "total used free")
GB = 1024 * gate.MB
AGENT_KEY = "agent-key-for-tests-0001"
OWN = {"Origin": "http://localhost", "Referer": "http://localhost/pages/job-photos.html?token=abc#x"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
SESSION = {"Authorization": "Bearer good-session"}
SIGN_IN = "Please sign in again, your file is still here"


@pytest.fixture()
def up(tmp_path, monkeypatch):
    import routes.static_files as sf
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(sf, "UPLOADS_DIR", uploads)
    monkeypatch.setattr(sf, "UPLOADS_INDEX", uploads / ".uploads-index.jsonl")
    monkeypatch.setattr(sf, "UPLOADS_SHADOW_LOG", uploads / ".uploads-auth-shadow.jsonl")
    monkeypatch.setattr(gate, "BUDGET_FILE", tmp_path / "db" / "anon-upload-budget.json")
    # the test machine's real free space must not decide these tests; the disk tests set their own
    monkeypatch.setattr(shutil, "disk_usage", lambda p: DU(100 * GB, 50 * GB, 50 * GB))
    for k in ("CLERK_PUBLISHABLE_KEY", "VITE_CLERK_PUBLISHABLE_KEY", "TENANT_NAME", "UPLOAD_POST_AUTH",
              "OVU_PUBLIC_BASE_URL", "CANVAS_REQUIRE_AUTH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-a")
    return sf


@pytest.fixture()
def clerk(up, monkeypatch):
    """Sign-in configured: 'good-session' verifies, every other token does not."""
    monkeypatch.setenv("CLERK_PUBLISHABLE_KEY", "pk_test_upload_post")
    monkeypatch.setenv("AGENT_API_KEY", AGENT_KEY)
    import services.auth as auth
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: "user_1" if t == "good-session" else None)
    monkeypatch.setattr(auth, "token_failure_reason", lambda t: "expired")
    return up


@pytest.fixture()
def enforce(monkeypatch):
    monkeypatch.setenv("UPLOAD_POST_AUTH", "enforce")


def _app(sf):
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "static_files" not in app.blueprints:
        app.register_blueprint(sf.static_files_bp)
    return app


def _client(sf):
    return _app(sf).test_client()


def _post(client, headers=None, data=PNG, name="IMG_0001.png", **kw):
    return client.post("/api/upload", data={"file": (io.BytesIO(data), name)},
                       content_type="multipart/form-data", headers=headers or {}, **kw)


def _stored(sf):
    return sorted(p.name for p in sf.UPLOADS_DIR.iterdir() if not p.name.startswith("."))


def _log(sf):
    path = sf.UPLOADS_DIR / gate.LOG_NAME
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _cookie(client, value):
    client.set_cookie(gate.GRANT_COOKIE, value, path=gate.GRANT_COOKIE_PATH)


# ---------------------------------------------------------------- each kind of caller

@pytest.mark.parametrize("headers", [
    SESSION,
    {"X-Agent-Key": AGENT_KEY},                         # an agent sends no Origin or Referer
])
def test_session_and_agent_key_upload_in_enforce(clerk, enforce, headers):
    r = _post(_client(clerk), headers=headers)
    assert r.status_code == 200, r.get_json()
    assert len(_stored(clerk)) == 1
    assert _log(clerk) == []


def test_session_cookie_uploads_in_enforce(clerk, enforce):
    c = _client(clerk)
    c.set_cookie("__session", "good-session")
    assert _post(c, headers=OWN).status_code == 200


def test_grant_header_uploads_in_enforce(clerk, enforce):
    r = _post(_client(clerk), headers={"X-Upload-Grant": clerk.mint_upload_grant()})
    assert r.status_code == 200, r.get_json()


def test_grant_cookie_uploads_from_this_install_in_enforce(clerk, enforce):
    c = _client(clerk)
    _cookie(c, clerk.mint_upload_grant())
    r = _post(c, headers=OWN)
    assert r.status_code == 200, r.get_json()
    assert _log(clerk) == []


@pytest.mark.parametrize("headers", [
    {},                                                 # no address at all
    {"Referer": "http://elsewhere.example/pages/x.html"},
    {"Origin": "null"},
])
def test_grant_cookie_alone_is_not_enough_from_elsewhere(clerk, enforce, headers):
    c = _client(clerk)
    _cookie(c, clerk.mint_upload_grant())
    r = _post(c, headers=headers)
    assert r.status_code == 401
    assert _stored(clerk) == []


def test_grant_of_another_install_is_refused(clerk, enforce, monkeypatch):
    grant = clerk.mint_upload_grant()                   # minted for tenant-a
    monkeypatch.setenv("JAMBOT_TENANT", "tenant-b")
    c = _client(clerk)
    assert _post(c, headers={**OWN, "X-Upload-Grant": grant}).status_code == 401
    _cookie(c, grant)
    assert _post(c, headers=OWN).status_code == 401
    assert _stored(clerk) == []
    assert _log(clerk)[-1]["reason"] == "grant-expired-or-invalid"


def test_expired_and_forged_grants_are_refused(clerk, enforce):
    expired = clerk.mint_upload_grant(ttl=-5)
    good = clerk.mint_upload_grant()
    forged = good[:-1] + ("0" if good[-1] != "0" else "1")
    c = _client(clerk)
    for grant in (expired, forged):
        assert _post(c, headers={**OWN, "X-Upload-Grant": grant}).status_code == 401
        _cookie(c, grant)
        assert _post(c, headers=OWN).status_code == 401
    assert _stored(clerk) == []


def test_anonymous_is_refused_in_enforce_and_told_what_to_do(clerk, enforce):
    r = _post(_client(clerk), headers=OWN)
    assert r.status_code == 401
    assert r.get_json()["error"] == SIGN_IN
    assert r.get_json()["code"] == "auth_required"
    assert _stored(clerk) == []
    assert _log(clerk)[0]["outcome"] == "refused"


def test_a_wrong_agent_key_is_anonymous(clerk, enforce):
    r = _post(_client(clerk), headers={**OWN, "X-Agent-Key": "wrong"})
    assert r.status_code == 401
    assert _log(clerk)[0]["reason"] == "agent-key-wrong"


@pytest.mark.parametrize("mode", ["log", "enforce"])
@pytest.mark.parametrize("headers", [
    {},
    {"Referer": "http://elsewhere.example/page"},
    {"Referer": "http://localhost.elsewhere.example/"},
    {"Referer": "http://localhost@elsewhere.example/"},
])
def test_anonymous_from_elsewhere_is_refused_in_both_modes(clerk, monkeypatch, mode, headers):
    monkeypatch.setenv("UPLOAD_POST_AUTH", mode)
    r = _post(_client(clerk), headers=headers)
    assert r.status_code == 401
    assert r.get_json()["code"] == "not_from_this_site"
    assert _stored(clerk) == []


def test_log_mode_is_the_default_and_logs_what_enforce_would_refuse(clerk):
    r = _post(_client(clerk), headers={**OWN, "Authorization": "Bearer stale"})
    assert r.status_code == 200, r.get_json()
    assert len(_stored(clerk)) == 1
    [row] = _log(clerk)
    assert set(row) == {"at", "mode", "outcome", "reason", "limit", "page", "size"}
    assert (row["mode"], row["outcome"], row["reason"]) == ("log", "let_through", "session-expired")
    assert row["page"] == "http://localhost/pages/job-photos.html"      # no query, no fragment
    assert row["size"] > len(PNG)
    assert "IMG_0001" not in json.dumps(row)


def test_referer_alone_names_this_install(clerk):
    assert _post(_client(clerk), headers={"Referer": OWN["Referer"]}).status_code == 200


def test_an_unknown_mode_is_log(clerk, monkeypatch):
    monkeypatch.setenv("UPLOAD_POST_AUTH", "enforced")
    assert _post(_client(clerk), headers=OWN).status_code == 200


@pytest.mark.parametrize("mode,status", [("enforce", 401), ("log", 413)])
def test_a_refused_body_is_never_read(clerk, monkeypatch, mode, status):
    monkeypatch.setenv("UPLOAD_POST_AUTH", mode)
    class Unreadable(io.BytesIO):
        def read(self, *a):
            raise AssertionError("the body of a refused upload was read")

        readinto = readline = read

    r = _client(clerk).post("/api/upload", content_type="multipart/form-data; boundary=x", headers=OWN,
                            environ_overrides={"wsgi.input": Unreadable(), "CONTENT_LENGTH": str(90 * gate.MB)})
    assert r.status_code == status


# ---------------------------------------------------------------- the limits without a credential

def test_the_limits_are_25_mb_a_file_100_mb_a_day_1_gb_free():
    assert gate.ANON_MAX_FILE_BYTES == 25 * gate.MB
    assert gate.ANON_DAILY_BYTES == 100 * gate.MB
    assert gate.ANON_FREE_FLOOR_BYTES == 1024 * gate.MB


@pytest.mark.parametrize("size", [25 * gate.MB + 1, 26 * gate.MB])
def test_anonymous_file_over_25_mb_is_refused(clerk, size):
    r = _post(_client(clerk), headers=OWN, data=b"\0" * size, name="big.bin")
    assert r.status_code == 413
    assert r.get_json()["code"] == "anon_too_large"
    assert _stored(clerk) == []
    assert _log(clerk)[-1]["limit"] == "file-too-large"


def test_the_owner_may_send_more_than_25_mb(clerk):
    r = _post(_client(clerk), headers=SESSION, data=b"\0" * (26 * gate.MB), name="big.bin")
    assert r.status_code == 200


def test_daily_total_is_kept_on_disk_and_starts_over_the_next_day(clerk, monkeypatch):
    monkeypatch.setattr(gate, "ANON_DAILY_BYTES", 2500)
    body = b"\0" * 900                                  # about 1100 bytes with the multipart frame
    first = _client(clerk)
    assert _post(first, headers=OWN, data=body).status_code == 200
    assert _post(first, headers=OWN, data=body).status_code == 200
    restarted = _client(clerk)                          # a new app: the count comes from the file
    r = _post(restarted, headers=OWN, data=body)
    assert r.status_code == 429
    assert r.get_json()["code"] == "anon_daily_limit"
    assert _log(clerk)[-1]["limit"] == "daily-limit"
    assert len(_stored(clerk)) == 2
    assert _post(restarted, headers={**OWN, **SESSION}, data=body).status_code == 200
    state = json.loads(gate.BUDGET_FILE.read_text())
    gate.BUDGET_FILE.write_text(json.dumps({"day": "2000-01-01", "bytes": state["bytes"]}))
    assert _post(restarted, headers=OWN, data=body).status_code == 200


def test_a_damaged_count_refuses_for_the_day(clerk):
    gate.BUDGET_FILE.parent.mkdir(parents=True)
    gate.BUDGET_FILE.write_text("not json")
    c = _client(clerk)
    assert _post(c, headers=OWN).status_code == 429
    assert _post(c, headers=OWN).status_code == 429
    assert json.loads(gate.BUDGET_FILE.read_text())["bytes"] == gate.ANON_DAILY_BYTES


def test_a_count_that_cannot_be_written_refuses(clerk, monkeypatch, tmp_path):
    (tmp_path / "a-file").write_text("x")
    monkeypatch.setattr(gate, "BUDGET_FILE", tmp_path / "a-file" / "budget.json")
    assert _post(_client(clerk), headers=OWN).status_code == 429


@pytest.mark.parametrize("total,free", [
    (10 * GB, 1 * GB - 1),                              # under 1 GB
    (100 * GB, 1 * GB - 1),                             # under 1 GB on a big disk
])
def test_anonymous_is_refused_on_a_nearly_full_disk_and_the_owner_is_not(clerk, monkeypatch, total, free):
    monkeypatch.setattr(shutil, "disk_usage", lambda p: DU(total, total - free, free))
    c = _client(clerk)
    r = _post(c, headers=OWN)
    assert r.status_code == 507
    assert r.get_json()["code"] == "anon_disk_low"
    assert r.get_json()["error"] == "There is no room for new files right now. Please try again later."
    assert _stored(clerk) == []
    assert _post(c, headers=SESSION).status_code == 200


def test_owner_on_a_full_disk_gets_a_clear_message_and_no_half_file(clerk, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda p: DU(100 * GB, 100 * GB, 10 * gate.MB))
    r = _post(_client(clerk), headers=SESSION)
    assert r.status_code == 507
    assert r.get_json()["code"] == "no_room"
    assert "no room left" in r.get_json()["error"] and "tell your assistant" in r.get_json()["error"]
    assert _stored(clerk) == []


def test_disk_filling_up_while_saving_leaves_no_half_file(clerk, monkeypatch):
    from werkzeug.datastructures import FileStorage

    def save(self, dst, buffer_size=16384):
        dst.write(b"half")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(FileStorage, "save", save)
    r = _post(_client(clerk), headers=SESSION)
    assert r.status_code == 507
    assert r.get_json()["code"] == "no_room"
    assert _stored(clerk) == []


def test_a_streamed_body_of_unsaid_size_is_refused_without_a_credential(clerk):
    r = _client(clerk).post("/api/upload", content_type="multipart/form-data; boundary=x",
                            headers={**OWN, "Transfer-Encoding": "chunked"})
    assert r.status_code == 411
    assert _stored(clerk) == []


# ---------------------------------------------------------------- the edges of the limits and the log

def test_the_file_itself_counts_against_the_floor_and_a_big_disk_needs_no_share(clerk, monkeypatch):
    monkeypatch.setattr(shutil, "disk_usage", lambda p: DU(1000 * GB, 999 * GB, 1 * GB + 1000))
    c = _client(clerk)
    assert _post(c, headers=OWN).status_code == 200
    assert _post(c, headers=OWN, data=b"\0" * 2000).status_code == 507


def test_a_disk_that_cannot_be_asked_refuses_without_a_credential_only(clerk, monkeypatch):
    def broken(path):
        raise OSError("no answer")

    monkeypatch.setattr(shutil, "disk_usage", broken)
    c = _client(clerk)
    assert _post(c, headers=OWN).status_code == 507
    assert _post(c, headers=SESSION).status_code == 200


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT])
def test_disk_filling_up_while_the_body_is_received(clerk, monkeypatch, code):
    import flask

    class Full(io.BytesIO):
        def write(self, data):
            raise OSError(code, "full")

    monkeypatch.setattr(flask.wrappers.Request, "_get_file_stream", lambda self, *a, **k: Full())
    r = _post(_client(clerk), headers=SESSION)
    assert r.status_code == 507
    assert r.get_json()["code"] == "no_room"


def test_the_daily_count_waits_for_its_lock(up):
    import fcntl
    import threading
    gate.BUDGET_FILE.parent.mkdir(parents=True)
    done = threading.Event()
    with open(f"{gate.BUDGET_FILE}.lock", "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        threading.Thread(target=lambda: (gate._charge_anonymous_day(1), done.set()), daemon=True).start()
        assert not done.wait(0.5), "the count was changed while another worker held it"
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    assert done.wait(5)


def test_a_large_log_is_rotated(clerk, monkeypatch):
    monkeypatch.setattr(gate, "_LOG_MAX_BYTES", 10)
    c = _client(clerk)
    for _ in range(3):
        assert _post(c, headers=OWN).status_code == 200
    assert len(_log(clerk)) == 1
    assert len((clerk.UPLOADS_DIR / (gate.LOG_NAME + ".1")).read_text().splitlines()) == 1


@pytest.mark.parametrize("referer,page", [
    ("https://localhost/uploads/roof-of-the-house__ab12.jpg", "https://localhost/uploads/..."),
    ("https://somebody@localhost/pages/a.html?q=1#x", "https://localhost/pages/a.html"),
    ("https://localhost/pages/a\x1b[2J.html", "https://localhost/pages/a[2J.html"),
    ("https://localhost/" + "p" * 500, "https://localhost/" + "p" * 182),
])
def test_what_the_log_leaves_out_of_the_page_address(referer, page):
    from flask import Flask
    with Flask(__name__).test_request_context(environ_overrides={"HTTP_REFERER": referer}):
        assert gate._page_address() == page


def test_the_public_address_of_the_install_counts_as_this_site(clerk, monkeypatch):
    # by Referer: the app's own cross-origin guard already answers a foreign Origin on a POST
    public = {"Referer": "https://jobs.example/pages/a.html"}
    c = _client(clerk)
    assert _post(c, headers=public).status_code == 401
    monkeypatch.setenv("OVU_PUBLIC_BASE_URL", "https://jobs.example:443/")
    assert _post(c, headers=public).status_code == 200


@pytest.mark.parametrize("headers", [
    {"Referer": "https://localhost:443/pages/a.html"},
    {"Referer": "http://localhost:80/pages/a.html"},
    {"Referer": "https://localhost/pages/a.html", "Host": "localhost:443"},
])
def test_a_default_port_is_still_this_site(clerk, headers):
    assert _post(_client(clerk), headers=headers).status_code == 200


# ---------------------------------------------------------------- what stays as it was

@pytest.mark.parametrize("mode", ["log", "enforce"])
def test_iphone_raw_body_still_uploads(clerk, monkeypatch, mode):
    monkeypatch.setenv("UPLOAD_POST_AUTH", mode)
    r = _client(clerk).post("/api/upload", data=b"\xff\xd8\xff\xe0jpeg", content_type="image/jpeg",
                            headers={**OWN, **SESSION})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["filename"].startswith("capture_") and r.get_json()["type"] == "image"


def test_iphone_raw_body_without_a_credential_follows_the_mode(clerk, monkeypatch):
    def send():
        return _client(clerk).post("/api/upload", data=b"\xff\xd8\xff\xe0jpeg", content_type="image/jpeg",
                                   headers=OWN)

    assert send().status_code == 200
    monkeypatch.setenv("UPLOAD_POST_AUTH", "enforce")
    assert send().status_code == 401


def test_a_file_without_a_name_still_uploads(clerk, enforce):
    from werkzeug.datastructures import FileStorage
    nameless = FileStorage(stream=io.BytesIO(b"\xff\xd8\xff\xe0jpeg"), filename="", content_type="image/jpeg")
    body = (b'--x\r\nContent-Disposition: form-data; name="file"; filename=""\r\n'
            b"Content-Type: image/jpeg\r\n\r\n" + nameless.read() + b"\r\n--x--\r\n")
    r = _client(clerk).post("/api/upload", data=body, content_type="multipart/form-data; boundary=x",
                            headers=SESSION)
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["filename"].startswith("capture_")


def test_without_sign_in_configured_everything_is_as_before(up, monkeypatch):
    monkeypatch.setenv("UPLOAD_POST_AUTH", "enforce")
    monkeypatch.setattr(gate, "ANON_MAX_FILE_BYTES", 10)
    monkeypatch.setattr(gate, "ANON_DAILY_BYTES", 10)
    r = _post(_client(up))                              # no credential, no Origin, no Referer
    assert r.status_code == 200, r.get_json()
    assert _log(up) == [] and not gate.BUDGET_FILE.exists()


def test_chunked_upload_is_unchanged(clerk, enforce):
    c = _client(clerk)
    start = {"name": "clip.mov", "size": 6}
    assert c.post("/api/upload/chunk/start", json=start, headers=OWN).status_code == 401
    r = c.post("/api/upload/chunk/start", json=start, headers=SESSION)
    assert r.status_code == 200
    r = c.post("/api/upload/chunk", content_type="multipart/form-data",       # no credential, as before
               data={"upload_id": r.get_json()["upload_id"], "offset": "0",
                     "file": (io.BytesIO(b"abcdef"), "clip.mov")})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["file_size"] == 6


def test_a_grant_cookie_only_client_is_not_rate_limited_like_a_stranger(clerk):
    from services.rate_limits import apply_endpoint_rate_limits
    app = _app(clerk)
    apply_endpoint_rate_limits(app, {}, {"static_files.upload_file": "2/minute"})
    owner, stranger = app.test_client(), app.test_client()
    _cookie(owner, clerk.mint_upload_grant())
    assert [_post(owner, headers=OWN).status_code for _ in range(4)] == [200] * 4
    assert [_post(stranger, headers=OWN).status_code for _ in range(3)] == [200, 200, 429]


# ---------------------------------------------------------------- the page that was served sets the grant

PAGE = """<!DOCTYPE html><html><head><title>t</title></head><body>
<script>fetch('/api/upload', {method: 'POST', body: new FormData()})</script></body></html>"""


@pytest.fixture()
def pages(clerk, tmp_path, monkeypatch):
    """A page an agent wrote (plain fetch, no token), private and public, behind the real page route."""
    import routes.canvas as canvas
    folder = tmp_path / "canvas-pages"
    folder.mkdir()
    (folder / "mine.html").write_text(PAGE)
    (folder / "open.html").write_text(PAGE)
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", folder)
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.setattr(canvas, "load_canvas_manifest",
                        lambda: {"pages": {"mine": {"is_public": False}, "open": {"is_public": True}}})
    app = _app(clerk)
    if canvas.canvas_bp.name not in app.blueprints:
        app.register_blueprint(canvas.canvas_bp)
    return app


def _grant_cookies(resp):
    return [h for h in resp.headers.getlist("Set-Cookie") if h.startswith(gate.GRANT_COOKIE + "=")]


@pytest.mark.parametrize("page", ["mine", "open"])
def test_old_page_keeps_uploading_after_the_token_lapses(pages, clerk, enforce, page):
    c = pages.test_client()
    c.set_cookie("__session", "good-session")
    served = c.get(f"/pages/{page}.html")
    assert served.status_code == 200
    [cookie] = _grant_cookies(served)
    for attribute in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/api/upload", "Max-Age=43200"):
        assert attribute in cookie
    assert "Domain=" not in cookie                      # this host only
    value = cookie.split(";")[0].split("=", 1)[1]
    assert value.encode() not in served.data            # no script sees it
    c.set_cookie("__session", "lapsed")                 # an hour later, phone was locked
    r = _post(c, headers={"Origin": "http://localhost", "Referer": f"http://localhost/pages/{page}.html"})
    assert r.status_code == 200, r.get_json()
    assert c.get("/api/uploads").status_code == 401     # not the listing


@pytest.mark.parametrize("has_grant", [True, False])
def test_forty_photos_three_at_a_time_an_hour_after_the_session_ran_out(pages, clerk, monkeypatch, has_grant):
    """The real limits. A signed-in owner's page was served; an hour later its token has run out and it
    sends 40 photos. With the grant it is the owner (all 40 land); without it, a stranger (5 a minute)."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    from services.rate_limits import apply_endpoint_rate_limits
    apply_endpoint_rate_limits(pages)
    browser = pages.test_client()
    browser.set_cookie("__session", "good-session")
    [cookie] = _grant_cookies(browser.get("/pages/mine.html"))
    grant = cookie.split(";")[0] if has_grant else "unrelated=1"
    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + 3600)
    headers = {**OWN, "Cookie": f"__session=lapsed; {grant}"}

    def photo(n):                                       # a client per thread, cookies as a header
        client = pages.test_client(use_cookies=False)
        return _post(client, headers=headers, name=f"IMG_{n:04d}.png").status_code

    with ThreadPoolExecutor(max_workers=3) as three_at_a_time:
        codes = list(three_at_a_time.map(photo, range(40)))
    if has_grant:
        assert codes == [200] * 40
        assert len(_stored(clerk)) == 40
        assert _log(clerk) == []
    else:
        assert codes.count(200) == 5 and codes.count(429) == 35


@pytest.mark.parametrize("mode", ["log", "enforce"])
@pytest.mark.parametrize("page,picture", [("desktop", "wallpaper.jpg"), ("image-splitter", "photo_cell_01.png")])
def test_an_old_installed_page_keeps_working(pages, clerk, monkeypatch, page, picture, mode):
    """These two keep their installed copy, so they send one POST and never try again, with the 60 s token
    the app pushed into them. The cookie that serving the page set is the owner's sign-in."""
    import time
    import routes.canvas as canvas
    from services.rate_limits import apply_endpoint_rate_limits
    monkeypatch.setenv("UPLOAD_POST_AUTH", mode)
    (canvas.CANVAS_PAGES_DIR / f"{page}.html").write_text(PAGE)
    apply_endpoint_rate_limits(pages)
    browser = pages.test_client()
    browser.set_cookie("__session", "good-session")
    [cookie] = _grant_cookies(browser.get(f"/pages/{page}.html"))
    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + 3600)
    headers = {"Origin": "http://localhost", "Referer": f"http://localhost/pages/{page}.html",
               "Authorization": "Bearer lapsed", "Cookie": f"__session=lapsed; {cookie.split(';')[0]}"}
    client = pages.test_client(use_cookies=False)
    codes = [_post(client, headers=headers, name=picture).status_code for _ in range(8)]
    assert codes == [200] * 8                           # a stranger gets 5 a minute
    assert len(_stored(clerk)) == 8
    assert _log(clerk) == [] and not gate.BUDGET_FILE.exists()

    del headers["Cookie"]                               # the same request without that cookie
    r = _post(client, headers=headers, name=picture)
    if mode == "enforce":
        assert r.status_code == 401 and r.get_json()["error"] == SIGN_IN
        assert len(_stored(clerk)) == 8
    else:
        assert r.status_code == 200
        assert _log(clerk)[-1]["outcome"] == "let_through" and gate.BUDGET_FILE.exists()


@pytest.mark.parametrize("token", [None, "lapsed"])
def test_a_visitor_of_a_public_page_gets_no_grant(pages, token):
    c = pages.test_client()
    if token:
        c.set_cookie("__session", token)
    served = c.get("/pages/open.html")
    assert served.status_code == 200
    assert _grant_cookies(served) == []


def test_the_app_shell_and_hub_refresh_sets_the_grant(clerk, enforce):
    c = _client(clerk)
    r = c.post("/api/uploads/grant", headers=SESSION)
    assert r.status_code == 200, r.get_json()
    [cookie] = _grant_cookies(r)
    assert "Path=/api/upload" in cookie and "HttpOnly" in cookie
    assert _post(c, headers=OWN).status_code == 200     # no Authorization header any more


def test_a_grant_cannot_renew_itself(clerk):
    c = _client(clerk)
    grant = clerk.mint_upload_grant()
    _cookie(c, grant)
    r = c.post("/api/uploads/grant", headers={**OWN, "X-Upload-Grant": grant})
    assert r.status_code == 401
    assert _grant_cookies(r) == []


# ---------------------------------------------------------------- the pages: retry, and name what is missing

@pytest.mark.parametrize("script", ["upload-patience.test.js", "upload-body-ios.test.js"])
def test_page_uploads(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    path = Path(__file__).parent / "js" / script
    done = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr

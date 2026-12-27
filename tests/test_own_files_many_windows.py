"""Several windows behind one address can open the app at the same time.

One opening asks for about forty of the app's own files. They all belong to one endpoint, so they shared
one limit of 200 a minute, and an office with a few desks was refused files the page needs. The app's own
files now have a limit of their own (services/own_files_limit.py); everything else keeps the default.

The first tests use a tiny Flask app set up like create_app does it, the last ones the real app.
"""

import pytest
from flask import Flask
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from services import own_files_limit


def build_app():
    app = Flask(__name__)
    limiter = Limiter(
        get_remote_address,
        app=app,
        default_limits=[own_files_limit.default_limit],
        storage_uri='memory://',
    )
    app.limiter = limiter

    @app.route('/src/<path:p>', methods=['GET', 'HEAD'])
    def serve_src(p):
        return 'ok'

    @app.route('/hub/<path:p>', methods=['GET', 'HEAD'])
    def serve_hub(p):
        return 'ok'

    @app.route('/api/x')
    def api_x():
        return 'ok'

    return app


@pytest.fixture()
def client():
    return build_app().test_client()


def test_own_files_not_limited_after_600_gets(client, monkeypatch):
    monkeypatch.delenv('RATELIMIT_DEFAULT', raising=False)
    statuses = [client.get('/src/a.js').status_code for _ in range(600)]
    assert statuses == [200] * 600


def test_file_without_ending_uses_default_limit(client, monkeypatch):
    monkeypatch.delenv('RATELIMIT_DEFAULT', raising=False)
    statuses = [client.get('/src/not-a-file').status_code for _ in range(201)]
    assert statuses[:200] == [200] * 200
    assert statuses[-1] == 429


def test_api_uses_default_limit(client, monkeypatch):
    monkeypatch.delenv('RATELIMIT_DEFAULT', raising=False)
    statuses = [client.get('/api/x').status_code for _ in range(201)]
    assert statuses[:200] == [200] * 200
    assert statuses[-1] == 429


def test_default_limit_larger_for_own_files(monkeypatch):
    monkeypatch.delenv('RATELIMIT_DEFAULT', raising=False)
    app = build_app()
    cases = [
        ('/hub/assets/a.js', 'GET'),
        ('/sounds/x.mp3', 'GET'),
        ('/takeoff/assets/a.CSS', 'GET'),
        ('/src/app.js', 'HEAD'),
    ]
    for path, method in cases:
        with app.test_request_context(path, method=method):
            assert own_files_limit.default_limit() == own_files_limit.OWN_FILES_LIMIT
    assert own_files_limit.OWN_FILES_LIMIT == '3000 per minute'


def test_default_limit_ordinary_for_other_requests(monkeypatch):
    monkeypatch.delenv('RATELIMIT_DEFAULT', raising=False)
    app = build_app()
    cases = [
        ('/hub/', 'GET'),
        ('/hub/version', 'GET'),
        ('/hub/api/x.json', 'GET'),
        ('/pages/a.js', 'GET'),
        ('/uploads/a.png', 'GET'),
        ('/api/upload', 'GET'),
        ('/src/app.js', 'POST'),
    ]
    for path, method in cases:
        with app.test_request_context(path, method=method):
            assert own_files_limit.default_limit() == '200 per minute'


def test_default_limit_env_var(monkeypatch):
    app = build_app()
    monkeypatch.setenv('RATELIMIT_DEFAULT', '50 per minute')
    with app.test_request_context('/api/x'):
        assert own_files_limit.default_limit() == '50 per minute'
    with app.test_request_context('/src/a.js'):
        assert own_files_limit.default_limit() == own_files_limit.OWN_FILES_LIMIT

    monkeypatch.setenv('RATELIMIT_DEFAULT', '')
    with app.test_request_context('/api/x'):
        assert own_files_limit.default_limit() == '200 per minute'


@pytest.fixture()
def real(monkeypatch):
    monkeypatch.delenv("RATELIMIT_DEFAULT", raising=False)
    from app import create_app
    from routes.static_files import static_files_bp
    app, _ = create_app(config_override={"TESTING": True})
    if "static_files" not in app.blueprints:
        app.register_blueprint(static_files_bp)

    @app.route("/api/anything-else")
    def anything_else():
        return "ok"

    return app.test_client()


def test_the_real_app_serves_ten_windows_from_one_address(real):
    codes = {real.get("/src/app.js").status_code for _ in range(400)}
    assert codes == {200}


def test_the_real_app_still_limits_everything_else(real):
    codes = [real.get("/api/anything-else").status_code for _ in range(201)]
    assert codes[-1] == 429 and 429 not in codes[:200]


def test_a_file_that_is_not_there_stays_limited(real):
    codes = [real.get("/src/nothing-here").status_code for _ in range(201)]
    assert codes[-1] == 429

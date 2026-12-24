"""The two old search-data routes answer 410, say so in the log and send nothing anywhere."""
import logging

import pytest
from flask import Flask


@pytest.fixture()
def client():
    # The shared test app is built without the canvas routes, so register them here.
    from routes.canvas import canvas_bp

    app = Flask(__name__)
    app.register_blueprint(canvas_bp)
    return app.test_client()


@pytest.mark.parametrize("method,path", [("get", "/api/dataforseo/balance"), ("post", "/api/dataforseo/proxy")])
def test_closed_and_logged(client, monkeypatch, caplog, method, path):
    import routes.canvas as canvas

    def never(*a, **k):
        raise AssertionError("a request left the app")

    monkeypatch.setenv("DATAFORSEO_LOGIN", "x")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "x")
    monkeypatch.setattr(canvas.http_requests, "get", never)
    monkeypatch.setattr(canvas.http_requests, "post", never)
    with caplog.at_level(logging.WARNING):
        r = getattr(client, method)(path, **({"json": {"endpoint": "appendix/user_data"}} if method == "post" else {}))
    assert r.status_code == 410
    assert "closed" in r.get_json()["error"]
    assert any("closed route called" in m and path in m for m in caplog.messages)

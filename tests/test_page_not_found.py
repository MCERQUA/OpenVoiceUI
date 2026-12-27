"""A page that is not there (/pages/<name>): it says which one, and offers two ways on inside the app."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def canvas(tmp_path, monkeypatch):
    import routes.canvas as canvas
    (tmp_path / "offer.html").write_text("<html>offer</html>")
    monkeypatch.setattr(canvas, "CANVAS_PAGES_DIR", tmp_path)
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", False)
    return canvas


@pytest.fixture()
def client(canvas):
    from app import create_app
    app, _ = create_app(config_override={"TESTING": True})
    if "canvas" not in app.blueprints:
        app.register_blueprint(canvas.canvas_bp)
    return app.test_client()


@pytest.mark.parametrize("path,words", [
    ("morning-brief.html", "morning brief"), ("Spring_2027_estimate.htm", "Spring 2027 estimate"),
    ("folder/price-list.html", "price list"), ("morning-brief", "morning brief"), ("-.html", "this one"),
])
def test_it_says_which_page_is_missing(client, path, words):
    r = client.get(f"/pages/{path}")
    assert r.status_code == 404
    assert r.mimetype == "text/html"
    text = r.get_data(as_text=True)
    assert f'<span id="name">{words}</span>' in text
    assert "All pages" in text and "Ask the assistant" in text


def test_a_page_that_comes_later_is_seen(client):
    headers = client.get("/pages/morning-brief.html").headers
    assert "no-store" in headers["Cache-Control"]
    assert headers["CDN-Cache-Control"] == "no-store"
    assert headers["Cloudflare-CDN-Cache-Control"] == "no-store"


def test_a_name_never_becomes_markup(client):
    r = client.get("/pages/%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E.html")
    text = r.get_data(as_text=True)
    assert r.status_code == 404
    assert "<img" not in text
    assert "&lt;img src=x onerror=alert(1)&gt;" in text


def test_a_very_long_name_is_cut(client):
    text = client.get("/pages/" + "a" * 200 + ".html").get_data(as_text=True)
    assert "a" * 80 in text and "a" * 81 not in text


@pytest.mark.parametrize("path", ["photo.png", "plan.json", "song.mp3", "old.html.bak-20260626"])
def test_other_files_keep_the_plain_answer(client, path):
    r = client.get(f"/pages/{path}")
    assert r.status_code == 404
    assert r.get_data(as_text=True) == "Page not found"


def test_pages_that_exist_are_not_touched(client):
    r = client.get("/pages/offer.html")
    assert r.status_code == 200 and "offer" in r.get_data(as_text=True)
    assert client.get("/pages/offer").status_code == 301


def test_without_a_session_nothing_tells_whether_a_page_exists(client, canvas, monkeypatch):
    import services.auth as auth
    monkeypatch.setattr(canvas, "CANVAS_REQUIRE_AUTH", True)
    monkeypatch.setattr(auth, "get_token_from_request", lambda: None)
    monkeypatch.setattr(auth, "verify_clerk_token", lambda t: None)
    missing, there = client.get("/pages/morning-brief.html"), client.get("/pages/offer.html")
    assert missing.status_code == there.status_code != 404
    assert "morning brief" not in missing.get_data(as_text=True)


def test_the_buttons_only_talk_to_the_app_around_it(canvas):
    """Opened on its own there is no app to talk to: the buttons stay hidden. The messages go to our own address only."""
    page = canvas._PAGE_MISSING
    assert '<div id="ways" hidden>' in page
    assert "window.parent !== window" in page and "location.origin)" in page
    assert "postMessage(what, '*')" not in page
    app = (ROOT / "src" / "app.js").read_text(encoding="utf-8")
    for action in re.findall(r"tell\(\{ action: '(\w+)'", page):
        assert f"case '{action}':" in app, f"the app does not know '{action}'"

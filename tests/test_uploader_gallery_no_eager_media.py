"""bulk-image-uploader.html: the gallery must never download videos on its own (2026-12-01).

The grid drew every file in Uploads at once, each video as a live <video preload=metadata
src="...#t=0.1">. On a tenant with 1,352 files (302 videos) an iPhone opening the page pulled
2.3 GB of video in bursts of up to 720 MB a minute; the /uploads/ limit answered with 429s that
WebKit retried (~8,000 requests a minute), and the owner's photo upload never reached the server.

The grid now renders one page of cards at a time and a video card is a still tile with no media
element; the video plays only in the lightbox after a tap.
"""
import re
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "default-pages" / "bulk-image-uploader.html"


def _render_body(src: str) -> str:
    """render()'s code without its comment lines (comments may describe the old markup)."""
    start = src.index("function render(){")
    end = src.index("// ── Lightbox ──", start)
    return "\n".join(line for line in src[start:end].splitlines() if not line.lstrip().startswith("//"))


def test_grid_creates_no_video_element():
    code = _render_body(PAGE.read_text(encoding="utf-8"))
    assert "<video" not in code, "render() builds a <video>: every video in Uploads downloads on page open"


def test_grid_is_paged():
    src = PAGE.read_text(encoding="utf-8")
    body = _render_body(src)
    assert re.search(r"\bconst PAGE\s*=\s*\d+", src), "no page size for the gallery"
    assert ".slice(0,shown)" in body, "render() draws the whole list instead of one page"
    assert 'id="more"' in src, "no 'Show more' control for the rest of the list"


def test_audio_cards_do_not_preload():
    body = _render_body(PAGE.read_text(encoding="utf-8"))
    for tag in re.findall(r"<audio[^>]*>", body):
        assert 'preload="none"' in tag, tag


def test_lightbox_still_plays_video():
    src = PAGE.read_text(encoding="utf-8")
    lb = src[src.index("function lbOpen("):src.index("function lbClose(")]
    assert "<video" in lb, "tapping a video card must still play it"

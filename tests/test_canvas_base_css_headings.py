"""The served canvas base CSS must never colour headings (2026-11-30).

A :where(h1..h4){color:...} rule has zero specificity but still matches the
heading, and a matching rule beats inheritance: unstamped light pages that let
headings inherit rendered white titles on white cards (a tenant approval page).
"""
import re

from services.canvas_styles import base_css_for, clear_base_css_cache


def _css(style_id):
    clear_base_css_cache()
    return base_css_for(style_id).decode('utf-8')


def test_legacy_base_does_not_colour_headings():
    css = _css(None)
    assert 'canvas-base-styles' in css
    assert not re.search(r'h[1-6][^{}]*\{[^}]*color', css), css


def test_preset_base_does_not_colour_headings():
    for sid in ('meridian', 'obsidian', 'velocity'):
        css = _css(sid)
        assert not re.search(r'h[1-6][^{}]*\{[^}]*color', css), (sid, css)


def test_body_colour_and_background_still_injected():
    css = _css(None)
    assert ':where(html,body){color:#e2e8f0;}:where(body){background:#0a0a0a;}' in css


def test_html_gets_no_background_so_the_page_s_own_fills_the_frame():
    for sid in (None, 'meridian', 'obsidian', 'velocity'):
        for selector, rules in re.findall(r'([^{}]+)\{([^{}]*)\}', _css(sid)):
            assert not ('html' in selector and 'background' in rules), (sid, selector)


def test_webp_has_its_own_type():
    import mimetypes
    import routes.canvas  # noqa: F401  (registers the types)
    assert mimetypes.guess_type('a.webp')[0] == 'image/webp'

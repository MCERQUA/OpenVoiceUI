"""The admin panel: JamBot look, one inline icon set, and nothing lost in the restyle.

tests/fixtures/admin_inventory.json is what the page had before the restyle (element ids, the
functions its handlers call, outside hosts). Removing one on purpose means editing that file.
"""

import colorsys
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "src" / "admin.html").read_text(encoding="utf-8")
BEFORE = json.loads((ROOT / "tests" / "fixtures" / "admin_inventory.json").read_text())

# Pictographs, dingbats, geometric shapes and the arrows that were used as icons.
# U+2192 is left out: it is punctuation in sentences ("primary -> fallback").
_EMOJI = re.compile("[\u2190\u2191\u2193-\u21ff\u2300-\u23ff\u25a0-\u27bf\u2b00-\u2bff\U0001F000-\U0001FAFF\ufe0f]")


def _decoded(text):
    text = html.unescape(text)
    return re.sub(r"\\u([0-9A-Fa-f]{4})", lambda m: chr(int(m[1], 16)), text)


def test_no_emoji_icons():
    found = [(n, line.strip()[:80]) for n, line in enumerate(PAGE.splitlines(), 1)
             if _EMOJI.search(_decoded(line))]
    assert not found, found


def test_every_icon_used_is_in_the_sprite():
    used = set(re.findall(r'href="#i-([a-z0-9-]+)"', PAGE))
    used |= set(re.findall(r"ic\('([a-z0-9-]+)'\)", PAGE))
    used |= set(re.findall(r"icon:'([a-z0-9-]+)'", PAGE))
    assert used and used <= set(re.findall(r'<symbol id="i-([a-z0-9-]+)"', PAGE))


def test_no_purple():
    assert not re.search(r"purple|violet", PAGE, re.I)
    for code in re.findall(r"#([0-9a-fA-F]{6})\b", PAGE):
        r, g, b = (int(code[i:i + 2], 16) / 255 for i in (0, 2, 4))
        hue, _, saturation = colorsys.rgb_to_hls(r, g, b)
        assert not (250 <= hue * 360 <= 330 and saturation > .25), code


def test_no_new_outside_addresses_and_no_browser_storage():
    # www.w3.org is the SVG namespace name, not something the page loads.
    assert set(re.findall(r"https?://[\w.-]+", PAGE)) <= set(BEFORE["hosts"]) | {"http://www.w3.org"}
    assert not re.search(r"(localStorage|sessionStorage|indexedDB)\s*[.\[]", PAGE)


def test_fonts_are_served_by_the_app():
    for url in re.findall(r"url\('(/src/fonts/[^']+)'\)", PAGE):
        assert (ROOT / url.lstrip("/")).is_file(), url


def test_all_ids_and_handlers_are_still_there():
    ids = set(re.findall(r'(?<![-\w])id="([A-Za-z][\w-]*)"', PAGE))
    handlers = {"%s %s" % m for m in re.findall(r'(?<![\w])(on[a-z]+)="\s*([A-Za-z_$][\w$.]*)\(', PAGE)}
    assert not set(BEFORE["ids"]) - ids
    # The workspace editor's oninput now checks a file is loaded before it marks it changed.
    assert not set(BEFORE["handlers"]) - handlers

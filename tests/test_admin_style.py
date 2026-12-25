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


def _icon_names():
    """Every name the page can ask for, also the ones that reach ic() through a variable."""
    used = set(re.findall(r'href="#i-([a-z0-9-]+)"', PAGE))
    used |= set(re.findall(r"icon:'([a-z0-9-]+)'", PAGE))              # ic(t.icon)
    table = re.search(r"const ICONS = \{([^}]*)\}", PAGE)[1]           # ic(ICONS[p.id]||'bot')
    used |= set(re.findall(r":'([a-z0-9-]+)'", table))
    for call in re.finditer(r"(?<![\w.])ic\(((?:[^()]|\([^()]*\))*)\)", PAGE):
        # quoted names in the argument, but not the values it is compared with
        used |= set(re.findall(r"(?<![=\[])'([a-z0-9-]+)'", call[1]))
    return used


def test_every_icon_used_is_in_the_sprite():
    used = _icon_names()
    assert {"bot", "hammer", "check", "x", "triangle-alert"} <= used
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
    urls = re.findall(r"url\('(/src/fonts/[^']+)'\)", PAGE)
    assert len(urls) == 2, urls
    for url in urls:
        assert (ROOT / url.lstrip("/")).is_file(), url


def test_all_ids_and_handlers_are_still_there():
    ids = set(re.findall(r'(?<![-\w])id="([A-Za-z][\w-]*)"', PAGE))
    handlers = {"%s %s" % m for m in re.findall(r'(?<![\w])(on[a-z]+)="\s*([A-Za-z_$][\w$.]*)\(', PAGE)}
    assert not set(BEFORE["ids"]) - ids
    # The workspace editor's oninput now checks a file is loaded before it marks it changed.
    assert not set(BEFORE["handlers"]) - handlers


def test_all_api_calls_are_still_there():
    calls = set(re.findall(r"""fetch\(\s*['"`](/[^'"`?$]*)""", PAGE))
    assert not set(BEFORE["api"]) - calls


def test_no_value_is_written_into_a_handler_as_script():
    """A quote in a file name closes the string in onclick="f('...')": escaping for HTML does not
    help, the browser decodes it before the code runs. Values travel in data- attributes."""
    handler = r'''\bon(?!mouse)[a-z]+="[^"\n]*?\\'[^"\n]*?\+[^"\n]*"'''
    found = [m[0][:100] for m in re.finditer(handler, PAGE)]
    assert not found, found


def test_icon_licence_travels_with_the_icons():
    assert "ISC License" in PAGE and "Permission to use, copy, modify" in PAGE and "Cole Bemis" in PAGE


def test_every_dataset_value_a_handler_reads_is_on_its_element():
    seen = 0
    for attrs, code in re.findall(r'((?:data-[ab]="[^"\n]*?" )+)on[a-z]+="([^"\n]*)"', PAGE):
        seen += 1
        assert set(re.findall(r"this\.dataset\.(\w+)", code)) <= set(re.findall(r"data-([ab])=", attrs)), code
    uses = len(re.findall(r'\bon[a-z]+="[^"\n]*this\.dataset\.', PAGE))
    builder = len(re.findall(r"""\?'[\w.]+\(this\.dataset\.a\)'|:'[\w.]+\(this\.dataset\.a\)'""", PAGE))
    assert seen >= 60 and uses <= seen and builder == 2


def test_ids_made_from_data_are_escaped():
    assert 'id="ali-\'+esc(p.id)+\'"' in PAGE
    assert 'id="pi-\'+esc(type)+\'-\'+esc(p.id)+\'"' in PAGE

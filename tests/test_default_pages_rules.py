"""House rules for every ready-made page in default-pages/ (retired pages excluded).

No purple, no emojis (line icons in inline SVG), nothing kept in the browser, no browser pop-ups,
a viewport line, and no code or styles loaded from another website beyond the listed libraries.
Comments are ignored: a note that says "never localStorage" is not a use of it.
"""
import colorsys
import html
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAGES = sorted((ROOT / 'default-pages').glob('*.html'))
# Pages owned by someone else at the time the rules were written: reported there, not enforced here.
NOT_HERE = {'sing-along.html'}

ALLOWED_SCRIPTS = (
    'https://cdn.jsdelivr.net/npm/leaflet@',
    'https://cdn.jsdelivr.net/npm/leaflet.markercluster@',
    'https://cdn.jsdelivr.net/npm/@xterm/',
    'https://cdn.jsdelivr.net/npm/jszip@',
    'https://unpkg.com/leaflet@',
    'https://unpkg.com/leaflet.markercluster@',
)
# The website style picker shows two well-known companies' own colors as choices for the customer's site.
ALLOWED_PURPLE = {'website-setup.html': ('#635BFF', '#4A154B')}
# The post feed carries the Hub's look, fonts included.
ALLOWED_STYLES = {'post-feed.html': ('https://fonts.googleapis.com/',)}

# Characters a phone draws as colour pictures. Plain text marks (check, cross) stay allowed.
EMOJI = re.compile(
    '[\U0001F000-\U0001FAFF\u2600-\u2712\u2714\u2716\u271D\u2721\u2728\u2733\u2734\u2744\u2747\u274C\u274E'
    '\u2753-\u2755\u2757\u2763\u2764\u2795-\u2797\u27A1\u27B0\u27BF\u2B05-\u2B07\u2B1B\u2B1C\u2B50\u2B55'
    '\u231A\u231B\u2328\u23CF\u23E9-\u23FA\u25B6\u25C0\uFE0F]'
)
STORAGE = re.compile(r'\b(localStorage|sessionStorage|indexedDB)\b')
POPUP = re.compile(r'(?<![\w.$])(?:window\s*\.\s*)?(alert|confirm|prompt)\s*\(')
HEX = re.compile(r'(?<![&\w])#([0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])')
RGB = re.compile(r'\brgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})')
HSL = re.compile(r'\bhsla?\(\s*(\d{1,3})(?:deg)?\s*,\s*(\d{1,3})%\s*,\s*(\d{1,3})%')
NAMED = re.compile(r'(?:color|background|border|fill|stroke)[\w-]*\s*[:=]\s*["\']?[^;"\'{}<>]*'
                   r'\b(purple|violet|indigo|rebeccapurple|blueviolet|darkviolet|orchid|plum)\b', re.I)


def strip_comments(text):
    text = re.sub(r'<!--.*?-->', ' ', text, flags=re.S)
    text = re.sub(r'(?<![\w/*"\'])/\*.*?\*/', ' ', text, flags=re.S)
    return re.sub(r'(?m)(^|[\s;{}(),])//(?![/\w-]+\.\w).*$', r'\1', text)


def readable(text):
    """The text as the browser shows it: character references and JavaScript escapes resolved."""
    text = html.unescape(text)
    text = re.sub(r'\\u\{([0-9a-fA-F]{1,6})\}', lambda m: chr(int(m.group(1), 16)), text)
    text = re.sub(r'\\u(d[89ab][0-9a-f]{2})\\u(d[c-f][0-9a-f]{2})',
                  lambda m: chr(0x10000 + ((int(m.group(1), 16) - 0xD800) << 10) + int(m.group(2), 16) - 0xDC00),
                  text, flags=re.I)
    return re.sub(r'\\u([0-9a-fA-F]{4})',
                  lambda m: m.group(0) if 0xD800 <= int(m.group(1), 16) <= 0xDFFF else chr(int(m.group(1), 16)), text)


def is_purple(r, g, b):
    hue, light, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    if r == g:          # hue exactly 240: navy and other true blues
        return False
    return 236 <= hue * 360 <= 310 and sat >= 0.3 and 0.12 <= light <= 0.92


def purple(text):
    found = []
    for m in HEX.finditer(text):
        h = m.group(1)
        if len(h) in (3, 4):
            h = ''.join(c * 2 for c in h[:3])
        if is_purple(*(int(h[i:i + 2], 16) for i in (0, 2, 4))):
            found.append(m.group(0))
    found += [m.group(0) + ')' for m in RGB.finditer(text) if is_purple(*(min(int(v), 255) for v in m.groups()))]
    for m in HSL.finditer(text):
        if 236 <= int(m.group(1)) <= 310 and int(m.group(2)) >= 30 and 12 <= int(m.group(3)) <= 92:
            found.append(m.group(0) + ')')
    found += [m.group(1) for m in NAMED.finditer(text)]
    return found


def emojis(text):
    return ['U+%04X' % ord(c) for c in EMOJI.findall(readable(text))]


def storage(text):
    return STORAGE.findall(strip_comments(text))


def popups(text):
    return POPUP.findall(strip_comments(text))


def viewport(text):
    return [] if re.search(r'<meta[^>]+name=["\']viewport["\'][^>]+width=device-width', text) else ['no viewport line']


def foreign(text, name=''):
    text = strip_comments(text)
    bad = []
    for url in re.findall(r'<script[^>]+src\s*=\s*["\']((?:https?:)?//[^"\']+)', text, re.I):
        if not url.startswith(ALLOWED_SCRIPTS):
            bad.append(url)
    for url in re.findall(r'["\']((?:https?:)?//[^"\'\s]+\.m?js)["\']', text):
        if not url.startswith(ALLOWED_SCRIPTS):
            bad.append(url)
    styles = re.findall(r'@import\s+(?:url\()?\s*["\']?((?:https?:)?//[^"\')\s]+)', text)
    for tag in re.findall(r'<link\b[^>]*>', text, re.I):
        if re.search(r'rel\s*=\s*["\']?stylesheet', tag, re.I):
            styles += re.findall(r'href\s*=\s*["\']((?:https?:)?//[^"\']+)', tag, re.I)
    allowed = ALLOWED_SCRIPTS + ALLOWED_STYLES.get(name, ())
    bad += [u for u in styles if not u.startswith(allowed)]
    return sorted(set(bad))


RULES = {'purple': purple, 'emoji': emojis, 'browser-storage': storage, 'popup': popups, 'viewport': viewport}
ENFORCED = [p for p in PAGES if p.name not in NOT_HERE]


def test_the_pages_are_found():
    assert len(ENFORCED) >= 20


@pytest.mark.parametrize('rule', sorted(RULES))
@pytest.mark.parametrize('page', ENFORCED, ids=lambda p: p.stem)
def test_page_keeps_the_rule(page, rule):
    found = RULES[rule](page.read_text(encoding='utf-8'))
    if rule == 'purple':
        found = [c for c in found if c not in ALLOWED_PURPLE.get(page.name, ())]
    assert not found, f'{page.name} breaks "{rule}": {found[:8]}'


@pytest.mark.parametrize('page', ENFORCED, ids=lambda p: p.stem)
def test_page_loads_nothing_foreign(page):
    found = foreign(page.read_text(encoding='utf-8'), page.name)
    assert not found, f'{page.name} loads from another website: {found[:8]}'


@pytest.mark.parametrize('rule,bad', [
    ('purple', '<style>a{color:#8b5cf6}</style>'),
    ('purple', '<style>a{background:rgba(99,102,241,.2)}</style>'),
    ('purple', '<style>a{border:1px solid purple}</style>'),
    ('emoji', '<button>\U0001F680 Go</button>'),
    ('emoji', '<button>&#128640; Go</button>'),
    ('emoji', "b.textContent = '\\ud83d\\ude80';"),
    ('emoji', '<span>\u2728</span>'),
    ('browser-storage', "<script>localStorage.setItem('a', 1)</script>"),
    ('browser-storage', "<script>var db = indexedDB.open('x')</script>"),
    ('popup', '<script>alert("x")</script>'),
    ('popup', '<script>if (window.confirm("x")) go()</script>'),
    ('popup', '<script>var n = prompt ("name")</script>'),
    ('viewport', '<html><head></head></html>'),
])
def test_the_rule_notices_bad_input(rule, bad):
    assert RULES[rule](bad), bad


@pytest.mark.parametrize('rule,good', [
    ('purple', '<style>a{color:#3b82f6;background:#1a1e2d;border-color:#ec4899}</style><a href="#add">&#10003;</a>'),
    ('emoji', '<span>&#10003; saved \u00b7 next \u2192</span>'),
    ('browser-storage', '<script>\n// never localStorage\nfetch("/api/x")</script><!-- no sessionStorage -->'),
    ('popup', '<script>askConfirm("x"); box.confirm(); buildPrompt()</script>'),
])
def test_the_rule_leaves_good_input_alone(rule, good):
    assert not RULES[rule](good), RULES[rule](good)


def test_the_foreign_rule_both_ways():
    assert foreign('<script src="https://evil.example/x.js"></script>')
    assert foreign("s.src = 'https://evil.example/x.min.js';")
    assert foreign("<style>@import url('https://fonts.googleapis.com/css2?family=Inter');</style>")
    assert foreign('<link rel="stylesheet" href="//fonts.example/a.css">')
    assert not foreign('<script src="https://cdn.jsdelivr.net/npm/jszip@3.10.1/dist/jszip.min.js"></script>')
    assert not foreign('<a href="https://example.com/help.html">help</a><script src="/jb/v1/x.js"></script>')

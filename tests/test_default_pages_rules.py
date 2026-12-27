"""House rules for every ready-made page in default-pages/ (retired pages excluded).

No purple, no emojis (line icons in inline SVG), nothing kept in the browser, no browser pop-ups,
a viewport line, and no code or styles loaded from another website beyond the listed libraries.
Comments are ignored: a note that says "never localStorage" is not a use of it. Only real comments:
two slashes inside a string are text.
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
ALLOWED_HOSTS = {'post-feed.html': ('https://fonts.googleapis.com', 'https://fonts.gstatic.com')}
# The setup page sends the app's own sign-in cookie with its requests; reading it there is not storage.
ALLOWED_COOKIE_READ = {'website-setup.html': 'document.cookie.match('}

# Characters a phone draws as colour pictures. Plain text marks (check, cross) stay allowed.
EMOJI = re.compile(
    '[\U0001F000-\U0001FAFF\u2600-\u2712\u2714\u2716\u271D\u2721\u2728\u2733\u2734\u2744\u2747\u274C\u274E'
    '\u2753-\u2755\u2757\u2763\u2764\u2795-\u2797\u27A1\u27B0\u27BF\u2B05-\u2B07\u2B1B\u2B1C\u2B50\u2B55'
    '\u231A\u231B\u2328\u23CF\u23E9-\u23FA\u25B6\u25C0\uFE0F]'
)
STORAGE = re.compile(r'\b(localStorage|sessionStorage|indexedDB|cookieStore|document\s*\.\s*cookie|document\s*\[\s*["\']cookie["\']\s*\])(?!\w)')
POPUP = re.compile(r'(?<![\w.$])(?:(?:window|self|parent|top|globalThis|frames)\s*\.\s*)*(alert|confirm|prompt)\s*\(')
HEX = re.compile(r'(?<![&\w])#([0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])')
# commas or spaces between the values, whole, decimal or percent
_NUM = r'(\d*\.?\d+)'
_SEP = r'(?:\s*,\s*|\s+)'
RGB = re.compile(r'\brgba?\(\s*' + _NUM + r'(%?)' + _SEP + _NUM + r'%?' + _SEP + _NUM + r'%?', re.I)
HSL = re.compile(r'\bhsla?\(\s*' + _NUM + r'(deg|turn)?' + _SEP + _NUM + r'%?' + _SEP + _NUM + r'%?', re.I)
NAMED = re.compile(r'(?:color|background|border|fill|stroke|shadow|gradient)[\w-]*\s*[:=(]\s*["\']?[^;"\'{}<>]*'
                   r'(?<![\w-])(purple|violet|indigo|rebeccapurple|blueviolet|darkviolet|darkorchid|darkmagenta'
                   r'|mediumpurple|mediumorchid|slateblue|darkslateblue|mediumslateblue|orchid|plum|magenta|fuchsia)(?![\w-])',
                   re.I)


BLOCK = re.compile(r'(<(script|style)\b[^>]*>)(.*?)(</\2\s*>|\Z)', re.S | re.I)
REGEX_LITERAL = re.compile(r'/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*')


def _script_without_comments(code):
    """Drop // and /* */ comments, stepping over strings, templates and regular expressions."""
    out, i, quote, last, braces = [], 0, '', '', []
    while i < len(code):
        c = code[i]
        if quote:
            if c == '\\':
                out.append(code[i:i + 2])
                i += 2
                continue
            if quote == '`' and code.startswith('${', i):     # code again, until the matching brace
                braces.append(0)
                quote, last = '', '{'
                out.append('${')
                i += 2
                continue
            if c == quote or (c == '\n' and quote != '`'):
                quote, last = '', c
        elif c in '"\'`':
            quote = c
        elif code.startswith('//', i):
            end = code.find('\n', i)
            i = len(code) if end < 0 else end
            continue
        elif code.startswith('/*', i):
            end = code.find('*/', i + 2)
            i = len(code) if end < 0 else end + 2
            out.append(' ')
            continue
        else:
            if c == '/' and (last in '(,=:[!&|?{};+-*%<>~^' or re.search(r'\b(return|typeof|case)\s*$', code[max(0, i - 10):i])):
                m = REGEX_LITERAL.match(code, i)
                if m:
                    out.append(m.group(0))
                    i, last = m.end(), 'a'
                    continue
            if braces and c == '{':
                braces[-1] += 1
            elif braces and c == '}':
                if braces[-1]:
                    braces[-1] -= 1
                else:
                    braces.pop()
                    quote = '`'
            if not c.isspace():
                last = c
        out.append(c)
        i += 1
    return ''.join(out)


def strip_comments(text):
    def block(m):
        body = m.group(3)
        if m.group(2).lower() == 'script':
            body = _script_without_comments(body)
        else:
            body = re.sub(r'/\*.*?\*/', ' ', body, flags=re.S)
        return m.group(1) + body + m.group(4)
    return BLOCK.sub(block, re.sub(r'<!--.*?-->', ' ', text, flags=re.S))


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
    for m in RGB.finditer(text):
        scale = 2.55 if m.group(2) else 1
        if is_purple(*(min(int(float(m.group(i)) * scale), 255) for i in (1, 3, 4))):
            found.append(m.group(0) + ')')
    for m in HSL.finditer(text):
        hue = float(m.group(1)) * (360 if (m.group(2) or '').lower() == 'turn' else 1) % 360
        if 236 <= hue <= 310 and float(m.group(3)) >= 30 and 12 <= float(m.group(4)) <= 92:
            found.append(m.group(0) + ')')
    found += [m.group(1) for m in NAMED.finditer(text)]
    return found


def emojis(text):
    return ['U+%04X' % ord(c) for c in EMOJI.findall(readable(text))]


def storage(text, name=''):
    text = strip_comments(text)
    if name in ALLOWED_COOKIE_READ:
        text = text.replace(ALLOWED_COOKIE_READ[name], ' ')
    return STORAGE.findall(text)


def popups(text):
    return POPUP.findall(strip_comments(text))


def viewport(text):
    return [] if re.search(r'<meta[^>]+name=["\']viewport["\'][^>]+width=device-width', text) else ['no viewport line']


# tags that fetch (or send to) what they name; a plain <a href> is only a link
FETCHING_TAG = re.compile(r'<(?:img|iframe|frame|audio|video|source|track|embed|object|input|form|button|link|use|image|base|meta)\b[^>]*>', re.I)
FETCHING_ATTR = re.compile(r'(?<![\w-])(?:src|srcset|data|action|formaction|poster|href)\s*=\s*["\']?((?:https?:)?//[^"\'\s>,]+)', re.I)


def foreign(text, name=''):
    text = strip_comments(text)
    bad = []
    scripts = re.findall(r'<script[^>]+src\s*=\s*["\']?((?:https?:)?//[^"\'\s>]+)', text, re.I)
    scripts += re.findall(r'["\']((?:https?:)?//[^"\'\s]+\.m?js)["\']', text)
    bad += [u for u in scripts if not u.startswith(ALLOWED_SCRIPTS)]
    other = re.findall(r'@import\s+(?:url\()?\s*["\']?((?:https?:)?//[^"\')\s]+)', text)
    other += re.findall(r'(?<![\w.])url\(\s*["\']?((?:https?:)?//[^"\')\s]+)', text)
    other += re.findall(r'\.(?:src|srcset|poster|action)\s*=\s*["\'`]((?:https?:)?//[^"\'`\s]+)', text)
    for tag in FETCHING_TAG.findall(text):
        other += FETCHING_ATTR.findall(tag)
        if re.search(r'http-equiv\s*=\s*["\']?refresh', tag, re.I):
            other += re.findall(r'url\s*=\s*((?:https?:)?//[^"\'\s>]+)', tag, re.I)
    hosts = ALLOWED_HOSTS.get(name, ())
    bad += [u for u in other if not (u.startswith(ALLOWED_SCRIPTS) or u in hosts or u.startswith(tuple(h + '/' for h in hosts)))]
    return sorted(set(bad))


RULES = {'purple': purple, 'emoji': emojis, 'browser-storage': storage, 'popup': popups, 'viewport': viewport}
ENFORCED = [p for p in PAGES if p.name not in NOT_HERE]


def test_the_pages_are_found():
    assert len(ENFORCED) >= 20


@pytest.mark.parametrize('rule', sorted(RULES))
@pytest.mark.parametrize('page', ENFORCED, ids=lambda p: p.stem)
def test_page_keeps_the_rule(page, rule):
    text = page.read_text(encoding='utf-8')
    found = RULES[rule](text, page.name) if rule == 'browser-storage' else RULES[rule](text)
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
    ('purple', '<style>a{color:hsl(262 83% 58%)}</style>'),
    ('purple', '<style>a{color:hsla(262.5deg, 83%, 58%, .4)}</style>'),
    ('purple', '<style>a{color:hsl(0.73turn 80% 60%)}</style>'),
    ('purple', '<style>a{color:rgb(139 92 246 / 40%)}</style>'),
    ('purple', '<style>a{color:rgb(54% 36% 96%)}</style>'),
    ('purple', '<style>a{color:mediumpurple}</style>'),
    ('purple', '<script>el.style.background = "linear-gradient(90deg, #111, slateblue)";</script>'),
    ('browser-storage', "<script>document.cookie = 'seen=1'</script>"),
    ('browser-storage', "<script>var a = document['cookie']</script>"),
    ('browser-storage', "<script>cookieStore.set('a', '1')</script>"),
    ('browser-storage', "<script>var s = 'see // here'; localStorage.setItem('a', 1)</script>"),
    ('browser-storage', '<script>var s = "a // b" + `c // ${localStorage.a}`</script>'),
    ('browser-storage', "<script>x.replace(/'/g, ''); var u = '//a'; sessionStorage.a = 1</script>"),
    ('popup', '<script>if (self.confirm("x")) go()</script>'),
    ('popup', '<script>parent.alert("x")</script>'),
    ('popup', '<script>window.parent.alert("x")</script>'),
])
def test_the_rule_notices_bad_input(rule, bad):
    assert RULES[rule](bad), bad


@pytest.mark.parametrize('rule,good', [
    ('purple', '<style>a{color:#3b82f6;background:#1a1e2d;border-color:#ec4899}</style><a href="#add">&#10003;</a>'),
    ('emoji', '<span>&#10003; saved \u00b7 next \u2192</span>'),
    ('browser-storage', '<script>\n// never localStorage\nfetch("/api/x")</script><!-- no sessionStorage -->'),
    ('popup', '<script>askConfirm("x"); box.confirm(); buildPrompt()</script>'),
    ('popup', '<script>window.parent.postMessage(x, "*"); dialog.parent.confirm = 1</script>'),
    ('purple', '<style>a{color:hsl(217 91% 60%);background:rgb(59 130 246);border-color:royalblue}</style>'),
    ('purple', '<button data-theme="x">Violet Hill</button>'),
    ('browser-storage', "<script>var a = 1; // localStorage is not used\nvar re = /\"/g; // nor sessionStorage\n</script>"),
    ('browser-storage', "<p>We don't keep anything // here</p><script>/* no document.cookie */</script>"),
])
def test_the_rule_leaves_good_input_alone(rule, good):
    assert not RULES[rule](good), RULES[rule](good)


def test_the_foreign_rule_both_ways():
    assert foreign('<script src="https://evil.example/x.js"></script>')
    assert foreign("s.src = 'https://evil.example/x.min.js';")
    assert foreign("<style>@import url('https://fonts.googleapis.com/css2?family=Inter');</style>")
    assert foreign('<link rel="stylesheet" href="//fonts.example/a.css">')
    for tag in ('<img src="https://x.example/a.png">', '<img srcset="//x.example/a.png 2x">',
                '<iframe src=https://x.example/></iframe>', '<video poster="https://x.example/p.jpg"></video>',
                '<form action="https://x.example/send">', '<link rel="preconnect" href="https://x.example">',
                '<style>a{background:url(https://x.example/a.png)}</style>',
                "<script>img.src = 'https://x.example/pixel.gif'</script>",
                '<meta http-equiv="refresh" content="0;url=https://x.example/">',
                '<object data="https://x.example/a.swf"></object>'):
        assert foreign(tag), tag
    assert foreign('<img src="https://fonts.gstatic.com.x.example/a.png">', 'post-feed.html')
    assert not foreign('<link rel="preconnect" href="https://fonts.gstatic.com">', 'post-feed.html')
    assert not foreign('<a href="https://example.com/">x</a><img src="/uploads/a.png" data-src="x"><meta content="https://x.example/og.png">')
    assert not foreign("<script>var u = new URL('https://example.com')</script>")
    assert not foreign('<script src="https://cdn.jsdelivr.net/npm/jszip@3.10.1/dist/jszip.min.js"></script>')
    assert not foreign('<a href="https://example.com/help.html">help</a><script src="/jb/v1/x.js"></script>')

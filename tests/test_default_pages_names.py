"""Every field, list and button written in a ready-made page has a name a screen reader can say.

A file field that the keyboard cannot reach (hidden, or display:none / visibility:hidden) needs none.
A field that is only invisible (opacity:0) can be reached and needs one. Controls built by scripts are not covered.
"""
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

PAGES = sorted((Path(__file__).resolve().parent.parent / 'default-pages').glob('*.html'))
VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}
HIDES = re.compile(r'(display\s*:\s*none|visibility\s*:\s*hidden)')
SPOKEN = re.compile(r'[^\W_]')


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.controls = []
        self.labelled = {}
        self.css = ''

    def handle_starttag(self, tag, attrs):
        node = {'tag': tag, 'attrs': {k: (v or '') for k, v in attrs}, 'text': '', 'line': self.getpos()[0]}
        if tag in ('input', 'select', 'button') and not any(n['tag'] == 'template' for n in self.stack):
            node['ancestors'] = list(self.stack)
            self.controls.append(node)
        if tag == 'img' and node['attrs'].get('alt'):
            self._say(node['attrs']['alt'])
        if tag not in VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]['tag'] == tag:
                closed = self.stack[i]
                del self.stack[i:]
                if tag == 'label' and closed['attrs'].get('for') and SPOKEN.search(closed['text']):
                    self.labelled[closed['attrs']['for']] = True
                return

    def _say(self, text):
        for node in reversed(self.stack):
            node['text'] += text
            if node['tag'] in ('select', 'textarea'):   # its choices are not a name for what surrounds it
                return

    def handle_data(self, data):
        if self.stack and self.stack[-1]['tag'] == 'style':
            self.css += data
        elif not (self.stack and self.stack[-1]['tag'] == 'script'):
            self._say(data)


def _fits(part, node):
    """One compound selector (input[type=file].x#y, .x, #y, label) against one element."""
    m = re.fullmatch(r'([a-z]+)?((?:\.[\w-]+|#[\w-]+|\[type=["\']?file["\']?\])*)', part)
    if not m or not part:
        return False
    tag, rest = m.group(1), m.group(2)
    if tag and tag != node['tag']:
        return False
    classes = node['attrs'].get('class', '').split()
    for piece in re.findall(r'\.[\w-]+|#[\w-]+|\[[^\]]+\]', rest):
        if piece[0] == '.' and piece[1:] not in classes:
            return False
        if piece[0] == '#' and piece[1:] != node['attrs'].get('id'):
            return False
        if piece[0] == '[' and node['attrs'].get('type', '').lower() != 'file':
            return False
    return True


def _unreachable(node, css):
    """A file field the keyboard cannot get to."""
    attrs = node['attrs']
    if attrs.get('type', '').lower() != 'file':
        return False
    if 'hidden' in attrs or HIDES.search(attrs.get('style', '')):
        return True
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    for selectors, body in re.findall(r'([^{}]+)\{([^{}]*)\}', css):
        if not HIDES.search(body):
            continue
        for selector in selectors.split(','):
            parts = selector.replace('>', ' ').split()
            if not parts or not _fits(parts[-1], node):
                continue
            above = list(node['ancestors'])
            for part in reversed(parts[:-1]):
                while above and not _fits(part, above[-1]):
                    above.pop()
                if not above:
                    break
                above.pop()
            else:
                return True
    return False


def _named(node, page):
    attrs, tag, kind = node['attrs'], node['tag'], node['attrs'].get('type', '').lower()
    if any(attrs.get(a, '').strip() for a in ('aria-label', 'aria-labelledby', 'title', 'placeholder')):
        return True
    if attrs.get('id') in page.labelled:
        return True
    if any(n['tag'] == 'label' and SPOKEN.search(n['text']) for n in node['ancestors']):
        return True
    if tag == 'button':
        return bool(SPOKEN.search(node['text']))
    if tag == 'input' and kind in ('submit', 'button', 'reset'):
        return bool(attrs.get('value', '').strip())
    if tag == 'input' and kind == 'image':
        return bool(attrs.get('alt', '').strip())
    return False


def nameless(html):
    """(line, tag, id) of every control without a name."""
    page = _Page()
    page.feed(html)
    page.close()
    return [(c['line'], c['tag'], c['attrs'].get('id', '')) for c in page.controls
            if c['attrs'].get('type', '').lower() != 'hidden'
            and not _named(c, page) and not _unreachable(c, page.css)]


@pytest.mark.parametrize('path', PAGES, ids=[p.name for p in PAGES])
def test_every_control_has_a_name(path):
    found = nameless(path.read_text(encoding='utf-8'))
    assert not found, '\n'.join(f'{path.name}:{line} <{tag} id="{i}"> has no name' for line, tag, i in found)


@pytest.mark.parametrize('path', PAGES, ids=[p.name for p in PAGES])
def test_a_name_does_not_say_what_kind_of_control_it_is(path):
    names = re.findall(r'aria-label="([^"]*)"', path.read_text(encoding='utf-8'))
    assert [n for n in names if re.search(r'\b(button|input)\b', n, re.I)] == []


@pytest.mark.parametrize('html', [
    '<input type="text">',
    '<select><option>One</option></select>',
    '<button><svg></svg></button>',
    '<button>&times;</button>',
    '<label><select><option>One</option></select></label>',
    '<style>input[type=file]{opacity:0}</style><input type="file">',
    '<style>.other input[type=file]{display:none}</style><div class="zone"><input type="file"></div>',
])
def test_the_check_sees_a_control_without_a_name(html):
    assert len(nameless(html)) == 1


@pytest.mark.parametrize('html', [
    '<input type="text" aria-label="Width">',
    '<input type="text" placeholder="Width">',
    '<label for="w">Width</label><input id="w" type="number">',
    '<label>Width <input type="number"></label>',
    '<button>Save</button>',
    '<button><img alt="Save"></button>',
    '<button><svg><title>Save</title></svg></button>',
    '<input type="hidden" name="a">',
    '<input type="file" hidden>',
    '<input type="file" style="display:none">',
    '<style>.drop input[type="file"]{display:none}</style><div class="drop"><input type="file"></div>',
    '<style>#pick{visibility:hidden}</style><input type="file" id="pick">',
    '<script>var x = "<button></button>";</script>',
])
def test_the_check_accepts_a_named_or_unreachable_control(html):
    assert nameless(html) == []

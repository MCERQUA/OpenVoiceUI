"""Which scripts a page needs before its first one can run, so that the browser can ask for them all at once.

A module script runs only after every file it imports has arrived, and the browser learns of an import only
when the file that names it is here. The list is read from the files: the static `import` and
`export ... from` lines, followed from the page's module scripts. `import(...)` is left to the page, which
asks for those files when it needs them. Standard library only.
"""
from __future__ import annotations

import html as _html
import re
from urllib.parse import urljoin

_LIMIT = 300                              # files followed: far above what a page has

_TOKEN = re.compile(r'''
    (?P<skip>\s+|//[^\n]*|/\*.*?(?:\*/|\Z))
  | (?P<str>'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*")
  | (?P<word>[\w$]+)
  | (?P<punct>.)
''', re.S | re.X)
_REGEX = re.compile(r'/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*')
_TEMPLATE = re.compile(r'(?:\\.|[^`\\$]|\$(?!\{))*(`|\$\{)?', re.S)
_NAMES_A_FILE = re.compile(r'\b(?:from|import)(?:\s|/\*.*?\*/|//[^\n]*\n)*(["\'])[^"\'\n]*\1', re.S)
_BEFORE_REGEX = frozenset('return typeof instanceof in of new delete void throw case do else yield await'.split())


def _tokens(code: str):
    """(kind, text, brace depth) of what is code: comments gone, strings, templates and patterns whole."""
    out, pos, depth, templates, end = [], 0, 0, [], len(code)
    while pos < end:
        m = _TOKEN.match(code, pos)
        kind, text, pos = m.lastgroup, m.group(), m.end()
        if kind == 'skip':
            continue
        if kind == 'str':
            out.append(('str', text[1:-1], depth))
        elif kind == 'word':
            out.append(('word', text, depth))
        elif text == '/':
            last = out[-1] if out else None
            opens = (last is None or (last[0] == 'punct' and last[1] not in ')]')
                     or (last[0] == 'word' and last[1] in _BEFORE_REGEX))
            found = _REGEX.match(code, pos - 1) if opens else None
            if found:
                pos = found.end()
                out.append(('value', '', depth))
            else:
                out.append(('punct', text, depth))
        elif text == '`' or (text == '}' and templates and templates[-1] == depth):
            if text == '}':
                templates.pop()                      # the end of a ${...}: the template goes on
            t = _TEMPLATE.match(code, pos)
            pos = t.end()
            if t.group(1) == '${':
                templates.append(depth)
                out.append(('punct', '(', depth))
            else:
                out.append(('value', '', depth))
        else:
            if text == '}':
                depth -= 1
            out.append(('punct', text, depth))
            if text == '{':
                depth += 1
    return out


def static_imports(code: str) -> list:
    """The specifiers of the static imports and re-exports of one module, in the order written."""
    ends = [m.end() for m in _NAMES_A_FILE.finditer(code)]
    if not ends:
        return []
    t = _tokens(code[:ends[-1]])              # nothing after the last one that names a file can matter
    found = []
    for i, (kind, text, depth) in enumerate(t):
        if kind != 'word' or depth != 0 or text not in ('import', 'export') or i + 1 >= len(t):
            continue
        if i and t[i - 1][:2] == ('punct', '.'):
            continue
        first = t[i + 1]
        if text == 'import' and first[0] == 'str':
            found.append(first[1])
            continue
        if text == 'export' and first[:2] not in (('punct', '{'), ('punct', '*')):
            continue
        for k in range(i + 1, len(t)):
            kk, tt = t[k][0], t[k][1]
            if kk == 'word' and tt == 'from' and k + 1 < len(t) and t[k + 1][0] == 'str':
                found.append(t[k + 1][1])
                break
            if not (kk in ('word', 'str') or (kk == 'punct' and tt in '{},*')):
                break                                # import(...), import.meta, an export without `from`
    return found


def entry_scripts(page: str) -> list:
    """The src of each module script of the page."""
    out = []
    for tag in re.findall(r'<script\b[^>]*>', re.sub(r'<!--.*?-->', '', page, flags=re.S), flags=re.I):
        src = re.search(r'\ssrc\s*=\s*["\']([^"\']+)["\']', tag)
        if src and re.search(r'\stype\s*=\s*["\']?module\b', tag, flags=re.I):
            out.append(src.group(1))
    return out


def module_graph(page: str, root: str, read) -> list:
    """URL paths under `root` of the page's module scripts and all they import, nearest first.

    `read(path below root)` gives the text of a file that may be served, else None: such a file is left out."""
    queue = [urljoin(root, s) for s in entry_scripts(page)]
    seen, out = set(), []
    while queue and len(seen) < _LIMIT:
        url = queue.pop(0)
        if url in seen or not url.startswith(root):
            continue
        seen.add(url)
        code = read(url[len(root):].split('?')[0])
        if code is None:
            continue
        out.append(url)
        queue += [urljoin(url, s) for s in static_imports(code) if s.startswith(('./', '../', '/'))]
    return out


_known: dict = {}                         # folder -> its list, read once per process


def links(folder: str, page: str, root: str, read, served) -> str:
    """One <link rel="modulepreload"> per file of the page's module graph that is (still) served.

    `fetchpriority="low"`: on a slow line the styles that the first paint waits for go first. Without it the
    scripts share the line with them and the empty page stays about twice as long."""
    urls = _known.get(folder)
    if urls is None:
        urls = _known[folder] = module_graph(page, root, read)
    return ''.join('<link rel="modulepreload" fetchpriority="low" href="%s">\n' % _html.escape(u[len(root):], quote=True)
                   for u in urls if served(u[len(root):].split('?')[0]))

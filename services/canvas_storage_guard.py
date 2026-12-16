"""Canvas pages must not keep state in the browser.

OpenVoiceUI is one user's terminal on their own VPS: the VPS is the source of truth.
A canvas page that saves to localStorage / sessionStorage / IndexedDB loses that
state the moment the owner switches device, browser or profile, and the agent can
never see it. State goes to the server instead: GET/POST /api/canvas/data/<name>.json.

This module finds REAL browser-storage calls in a page:
  * only executable JavaScript is scanned: inline <script> bodies (JS types only)
    and on*="..." event-handler attributes. Visible text, <!-- HTML comments -->,
    JSON-LD and templates are ignored;
  * inside the JS, comments and string/template/regex literals are masked first,
    so `// never use localStorage.setItem` or "no localStorage here" never match;
  * one narrow exception: reading Clerk's own session keys
    (`localStorage.getItem('__clerk...')`) - Clerk writes those itself, the page
    only reads its auth token to call the API.

Used by the canvas page write routes (reject with 422 + instructions) and by the
page linter (advisory, covers pages the agent wrote straight to disk).
"""
from __future__ import annotations

import html as _html
import re

STORAGE_APIS = ('localStorage', 'sessionStorage', 'indexedDB')

# window.localStorage.setItem(...), localStorage?.getItem(...), indexedDB.open(...)
_CALL_RE = re.compile(
    r'(?<![\w$])(localStorage|sessionStorage|indexedDB)\s*(?:\?\.|\.)\s*'
    r'(setItem|getItem|removeItem|clear|key|open|deleteDatabase)\b'
)
# localStorage['x'] / localStorage.foo = ... (property-style storage)
_INDEX_RE = re.compile(
    r'(?<![\w$])(localStorage|sessionStorage)\s*(?:\[|\.\s*(?!setItem|getItem|removeItem|clear|key|length)[A-Za-z_$][\w$]*\s*=(?!=))'
)
# const s = window.localStorage;  (an alias the call regex would never see again)
_ALIAS_RE = re.compile(
    r'(?:(?<![=!<>])=(?!=)|\|\||\?\?|\breturn)\s*(?:(?:window|self|globalThis)\s*\.\s*)?'
    r'(localStorage|sessionStorage|indexedDB)\s*(?=[;,)\n}]|$)'
)

_ALLOWED_READ_KEY_PREFIXES = ('__clerk',)

_JS_TYPES = {'', 'text/javascript', 'application/javascript', 'module',
             'text/ecmascript', 'application/ecmascript', 'text/babel', 'text/jsx'}

_SCRIPT_OPEN_RE = re.compile(r'<script\b([^>]*)>', re.I)
_SCRIPT_CLOSE_RE = re.compile(r'</script\s*>', re.I)
_TYPE_ATTR_RE = re.compile(r'\btype\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))', re.I)
_EVENT_ATTR_RE = re.compile(r'\son[a-z]+\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.I)

# A '/' after one of these starts a regex literal, not a division.
_REGEX_PRECEDERS = set('(,=:[!&|?{};+-*%<>~^')
_REGEX_KEYWORDS = {'return', 'typeof', 'instanceof', 'in', 'of', 'new', 'delete',
                   'void', 'throw', 'case', 'do', 'else', 'yield', 'await'}


def mask_js(src: str) -> str:
    """Same-length copy of `src` with comments and literal contents blanked.

    Strings, template text and regex bodies become spaces (their quotes stay), so
    positions in the mask line up with the original. `${...}` inside a template
    literal stays code. Best effort, never raises.
    """
    return _mask_js(src)[0]


def _line_fallback_mask(src: str) -> str:
    """Coarse mask for JS the lexer could not finish (e.g. a template literal opened
    with ` and closed with ' - a syntax error that would otherwise hide every line
    after it): blank only whole-line // and /* ... */ comment lines."""
    out = []
    in_block = False
    for line in src.split('\n'):
        st = line.strip()
        if in_block:
            out.append(' ' * len(line))
            if '*/' in st:
                in_block = False
            continue
        if st.startswith('//') or st.startswith('*'):
            out.append(' ' * len(line))
            continue
        if st.startswith('/*'):
            out.append(' ' * len(line))
            in_block = '*/' not in st
            continue
        cut = re.search(r'(^|\s)//', line)
        out.append(line[:cut.start()] + ' ' * (len(line) - cut.start()) if cut else line)
    return '\n'.join(out)


def _mask_js(src: str):
    """(mask, clean): clean is False when the source ended inside a literal/comment."""
    unterminated = False
    out = list(src)
    n = len(src)
    i = 0
    # stack of open template literals: each entry is the brace depth of the
    # `${` expression we are currently inside (None = in template text)
    tmpl: list = []
    last_sig = ''          # last significant code char
    last_word = ''

    def blank(a, b):
        for k in range(a, min(b, n)):
            if out[k] != '\n':
                out[k] = ' '

    while i < n:
        if tmpl and tmpl[-1] is None:
            # inside template-literal text
            j = i
            while j < n:
                c = src[j]
                if c == '\\':
                    j += 2
                    continue
                if c == '`':
                    break
                if c == '$' and j + 1 < n and src[j + 1] == '{':
                    break
                j += 1
            blank(i, j)
            if j >= n:
                unterminated = True
                break
            if src[j] == '`':
                tmpl.pop()
                i = j + 1
                last_sig, last_word = '`', ''
                continue
            tmpl[-1] = 0          # entering ${ expression at depth 0
            i = j + 2
            last_sig, last_word = '{', ''
            continue

        c = src[i]
        if c == '/' and i + 1 < n and src[i + 1] == '/':
            j = src.find('\n', i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
            continue
        if c == '/' and i + 1 < n and src[i + 1] == '*':
            j = src.find('*/', i + 2)
            if j < 0:
                unterminated = True
            j = n if j < 0 else j + 2
            blank(i, j)
            i = j
            continue
        if c == '<' and src.startswith('<!--', i):      # legacy HTML-like comment in JS
            j = src.find('\n', i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
            continue
        if c in ('"', "'"):
            j = i + 1
            while j < n and src[j] != c and src[j] != '\n':
                j += 2 if src[j] == '\\' else 1
            blank(i + 1, j)
            i = j + 1
            last_sig, last_word = c, ''
            continue
        if c == '`':
            tmpl.append(None)
            i += 1
            continue
        if c == '/' and (last_sig == '' or last_sig in _REGEX_PRECEDERS or last_word in _REGEX_KEYWORDS):
            j = i + 1
            in_class = False
            while j < n and src[j] != '\n':
                ch = src[j]
                if ch == '\\':
                    j += 2
                    continue
                if ch == '[':
                    in_class = True
                elif ch == ']':
                    in_class = False
                elif ch == '/' and not in_class:
                    break
                j += 1
            blank(i + 1, j)
            i = j + 1
            last_sig, last_word = '/', ''
            continue
        if tmpl and isinstance(tmpl[-1], int):
            if c == '{':
                tmpl[-1] += 1
            elif c == '}':
                if tmpl[-1] == 0:
                    tmpl[-1] = None          # back to template text
                    i += 1
                    continue
                tmpl[-1] -= 1
        if c.isalnum() or c in '_$':
            j = i
            while j < n and (src[j].isalnum() or src[j] in '_$'):
                j += 1
            last_word = src[i:j]
            last_sig = 'a'
            i = j
            continue
        if not c.isspace():
            last_sig, last_word = c, ''
        i += 1
    if tmpl:
        unterminated = True
    return ''.join(out), not unterminated


def _first_string_arg(src: str, pos: int):
    """The literal value of the first argument of the call whose '(' is at/after pos."""
    m = re.compile(r'\s*\(\s*(["\'`])').match(src, pos)
    if not m:
        return None
    q = m.group(1)
    start = m.end()
    end = src.find(q, start)
    if end < 0:
        return None
    val = src[start:end]
    if q == '`' and '${' in val:
        return None
    return val


def _js_findings(src: str, where: str, line_offset: int):
    masked, clean = _mask_js(src)
    if not clean:
        masked = _line_fallback_mask(src)
    found = []
    seen = set()

    def add(m, api, method, kind):
        if m.start() in seen:
            return
        seen.add(m.start())
        line = line_offset + src.count('\n', 0, m.start())
        ls = src.rfind('\n', 0, m.start()) + 1
        le = src.find('\n', m.end())
        le = len(src) if le < 0 else le
        found.append({'api': api, 'method': method, 'kind': kind, 'where': where,
                      'line': line, 'snippet': src[ls:le].strip()[:160]})

    for m in _CALL_RE.finditer(masked):
        api, method = m.group(1), m.group(2)
        if api == 'indexedDB' and method not in ('open', 'deleteDatabase'):
            continue
        if api != 'indexedDB' and method in ('open', 'deleteDatabase'):
            continue
        if api == 'localStorage' and method == 'getItem':
            key = _first_string_arg(src, m.end())
            if key and key.startswith(_ALLOWED_READ_KEY_PREFIXES):
                continue                      # reading Clerk's own session token
        add(m, api, method, 'call')
    for m in _INDEX_RE.finditer(masked):
        add(m, m.group(1), 'property', 'property')
    for m in _ALIAS_RE.finditer(masked):
        add(m, m.group(1), 'alias', 'alias')
    return found


def find_browser_storage(text: str, *, is_js_file: bool = False) -> list[dict]:
    """Every real browser-storage use in a canvas page (or a .js file next to one).

    Returns [{api, method, kind, where, line, snippet}], empty if clean.
    """
    if not text:
        return []
    if is_js_file:
        return _js_findings(text, 'script', 1)

    found = []
    i, n = 0, len(text)
    html_parts = []           # non-script, non-comment HTML (for event attributes)
    while i < n:
        c_at = text.find('<!--', i)
        s_m = _SCRIPT_OPEN_RE.search(text, i)
        s_at = s_m.start() if s_m else -1
        if c_at >= 0 and (s_at < 0 or c_at < s_at):
            html_parts.append((i, text[i:c_at]))
            end = text.find('-->', c_at + 4)
            i = n if end < 0 else end + 3
            continue
        if s_at < 0:
            html_parts.append((i, text[i:]))
            break
        html_parts.append((i, text[i:s_at]))
        close = _SCRIPT_CLOSE_RE.search(text, s_m.end())
        body_end = close.start() if close else n
        attrs = s_m.group(1) or ''
        tm = _TYPE_ATTR_RE.search(attrs)
        stype = ''
        if tm:
            stype = (tm.group(1) or tm.group(2) or tm.group(3) or '').strip().lower()
        if stype in _JS_TYPES:
            body = text[s_m.end():body_end]
            found.extend(_js_findings(body, 'script', 1 + text.count('\n', 0, s_m.end())))
        i = close.end() if close else n

    for base, chunk in html_parts:
        for m in _EVENT_ATTR_RE.finditer(chunk):
            val = m.group(1) if m.group(1) is not None else m.group(2)
            line = 1 + text.count('\n', 0, base + m.start())
            for f in _js_findings(_html.unescape(val), 'event-attribute', line):
                f['line'] = line
                found.append(f)
    found.sort(key=lambda f: f['line'])
    return found


DATA_API_EXAMPLE = (
    "const r = await fetch('/api/canvas/data/<page>-state.json'); let state = await r.json();   // {} if none yet\n"
    "state.items = items;\n"
    "await fetch('/api/canvas/data/<page>-state.json', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(state)});"
)

MIGRATION_SHIM = (
    "Existing page with saved browser data: on init GET /api/canvas/data/<page>-state.json; "
    "if it is empty AND the old browser key exists, POST that old value to the server ONCE; "
    "from then on read and write the server only (no more setItem)."
)


def rejection_payload(findings: list[dict], filename: str) -> dict:
    """The 422 body an agent gets back: what is wrong and exactly what to do instead."""
    apis = sorted({f['api'] for f in findings})
    return {
        'error': 'browser_storage_forbidden',
        'code': 'browser_storage_forbidden',
        'filename': filename,
        'message': (
            f'{filename} was NOT saved: it keeps state in the browser ({", ".join(apis)}). '
            'Canvas pages must store state on the server - the VPS is the source of truth; browser '
            'storage is lost on another device/browser and the agent can never see it. This applies to '
            'updates of existing pages too: move the page state to the server, then save again.'
        ),
        'violations': findings[:20],
        'fix': ('Replace every localStorage/sessionStorage/indexedDB use with the canvas data API: '
                'GET /api/canvas/data/<name>.json returns the saved JSON ({} when none), '
                'POST /api/canvas/data/<name>.json with a JSON body saves it. Use one file per page, '
                'e.g. <page>-state.json.'),
        'example': DATA_API_EXAMPLE,
        'migration': MIGRATION_SHIM,
        'allowed': "Reading Clerk's own session key (localStorage.getItem('__clerk_db_jwt')) is allowed.",
    }


def lint_issue(findings: list[dict]) -> str | None:
    """One-line page-linter issue (advisory) for pages written outside the API."""
    if not findings:
        return None
    first = findings[0]
    return (f'BROWSER-STORAGE: {len(findings)} browser-storage use(s) '
            f'(line {first["line"]}: {first["snippet"][:80]}). Canvas pages must keep state on the '
            f'server: GET/POST /api/canvas/data/<page>-state.json. Existing data: on init GET the '
            f'server JSON; if empty and the old browser key exists, POST it once; then server only.')

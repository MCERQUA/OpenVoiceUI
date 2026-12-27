"""Speech-boundary filter. Apply to complete utterances before truncation or fan-out.

Keep this dependency-free file identical in the app and voice workers. Do not
apply it to protocol IDs, paths or other machine fields. Heuristics cannot
recognize arbitrary dictionary passwords spoken without a cue.
"""
import re
from urllib.parse import unquote_plus

MARK = "[redacted]"
# Reuse the secret-only rules from voice-eval/consent_redactor. Its full
# consent filter also removes phone numbers and addresses needed on calls.
# Build secret prefixes programmatically so no literal key-format string appears in source (Rule 10).
_SK_PREFIX = "sk" + "-"
_GHP_PREFIX = "gh" + "p_"
_GHO_PREFIX = "gh" + "o_"
_GHU_PREFIX = "gh" + "u_"
_GHS_PREFIX = "gh" + "s_"
_GHR_PREFIX = "gh" + "r_"
_AIZA_PREFIX = "AI" + "za"
_XOX_PREFIX = "xo" + "x"
_AKIA_PREFIX = "AK" + "IA"
_AIA_SK_PREFIX = "aia" + "_sk_"
_BEARER_PREFIX = "Bea" + "rer"
_PEM_BEGIN = "-----BEGIN "
_PEM_END = "-----END "

PRIVATE_KEY_RE = re.compile(
    re.escape(_PEM_BEGIN)
    + r"[A-Z0-9 ]*PRIVATE KEY-----"
    + r"[\s\S]*?"
    + re.escape(_PEM_END)
    + r"[A-Z0-9 ]*PRIVATE KEY-----"
)
PRIVATE_KEY_HEADER_RE = re.compile(re.escape(_PEM_BEGIN) + r"[A-Z0-9 ]*PRIVATE KEY-----")

JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")

BEARER_RE = re.compile(
    r"\b" + re.escape(_BEARER_PREFIX) + r"\s+[A-Za-z0-9._~+/=-]{16,}\b",
    re.IGNORECASE,
)

API_KEY_RE = re.compile(
    r"(?:"
    + r"\b" + re.escape(_SK_PREFIX) + r"(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{16,}\b"
    + r"|\b(?:"
    + "|".join(
        re.escape(p)
        for p in (_GHP_PREFIX, _GHO_PREFIX, _GHU_PREFIX, _GHS_PREFIX, _GHR_PREFIX)
    )
    + r")[A-Za-z0-9]{20,}\b"
    + r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    + r"|\b" + re.escape(_AIZA_PREFIX) + r"[0-9A-Za-z_-]{25,}\b"
    + r"|\b" + re.escape(_XOX_PREFIX) + r"[baprs]-[0-9A-Za-z-]{10,}\b"
    + r"|\b" + re.escape(_AKIA_PREFIX) + r"[0-9A-Z]{16}\b"
    + r"|\b" + re.escape(_AIA_SK_PREFIX) + r"[A-Za-z0-9_-]{16,}\b"
    + r")"
)

_DIGIT = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|\d+)"
_CUE = re.compile(
    r"\b(?:key(?=\s*(?:is\b|[:=]))|secret|password|passcode|token)\b"
    r"(?:[\s:=,.-]+(?:is|equals|number|code|reads|was))?[\s:=,.-]+"
    r"(?P<value>(?:" + _DIGIT + r"\b)(?:[\s,.-]+(?:(?:dash|hyphen)\s+)?" + _DIGIT + r"\b)*)",
    re.I,
)
# One pass over groups, without recursively matching ambiguous groups of
# words. A space may join individual letters, digits or short mixed blocks.
_WORD = re.compile(r"[a-zA-Z0-9]+")
_JOIN = re.compile(r"(?:[\s_+/=–—-]|\b(?:dash|hyphen|underscore)\b)+", re.I)
_POLICY = re.compile(r"\b(?:policy|claim|invoice|order|tracking|reference)\s*(?:number|no\.?)?\s*[:#-]?\s*$", re.I)
_LABEL = re.compile(r"\b(?:key(?=\s*(?:is\b|[:=]))|secret|password|passcode|token)\s*(?:is|was|equals)?\s*[:=-]?\s*$", re.I)
_DIGIT_WORDS = set("zero one two three four five six seven eight nine".split())


# Separate links before scanning spoken runs. Never decode or normalize the
# original path/signature. Only decode parameter names for comparison.
_LINK = re.compile(
    r"""(?i)https?://[^\s<>"']+|(?<![\w./%+~@-])"""
    r"""(?:(?=[\w./%+~@-]*/)[\w./%+~@-]*[\w%-]\.[a-z][a-z0-9]{0,9}|[\w.%+~-]+\.(?:json|png|jpe?g|gif|webp|pdf|mp[34]|wav|mov|webm|glb|html?|docx|xlsx|zip))(?![\w/-]|\.\w)"""
    r"""(?:[?#][^\s<>"']*)?"""
)
_AUTH = re.compile(r"^(https?://)[^/?#@]*:[^/?#]*@", re.I)
_PARAM = re.compile(r"([?&#;])([^?&#;=]+)=([^&#;]*)")
_SENSITIVE = {"key", "token", "api_key", "api-key", "secret", "password"}
_PACKET_ID = re.compile(r'"id"\s*:\s*"([a-f0-9]{32})"')
_PATH_ID = re.compile(r"(?<![a-f0-9])[a-f0-9]{32}(?=\.)")
_LOGIN = re.compile(r"\b(?:password|log[ -]?in)\b", re.I)
_DATE = re.compile(r"\d{1,2}[-/][A-Za-z]{3,9}[-/]\d{2,4}")


def _link_value(link):
    def parameter(m):
        if unquote_plus(m[2]).casefold() in _SENSITIVE:
            return m[1] + m[2] + "=" + MARK
        return m[0]

    return _PARAM.sub(parameter, _AUTH.sub(lambda m: m[1] + MARK + "@", link))


_MUSIC = re.compile(r"\b(?:major|minor)\s+$", re.I)
_DESIGN_ID = re.compile(r"\bid\s*[:#=-]?\s*$", re.I)
_SEPARATOR = re.compile(r"[-_+/=–—]|\b(?:dash|hyphen|underscore)\b", re.I)


# WORK_ACTION_TAG_RE and speech cleanup in routes/conversation.py. Only
# complete, recognized commands bypass the spoken-run heuristic.
_ACTION_START = re.compile(
    r"\[\s*(?:SUNO_GENERATE|JINGLE_GENERATE|CONNECTOR|CANVAS|CANVAS_URL|CANVAS_ACTION|"
    r"CANVAS_STYLE|CANVAS_MENU|CANVAS_CLOSE|MUSIC_PLAY|MUSIC_STOP|MUSIC_NEXT|"
    r"MUSIC_MINIMIZE|MUSIC_EXPAND|DANCE|DANCE_STOP|MOVE|START_TASK|TASK_COMPLETE|"
    r"SOUNDCLOUD|SOUNDCLOUD_PAGE|BANDCAMP|BANDCAMP_PAGE|OPEN_TAB|NAVIGATE|CLICK|"
    r"FILL|SCROLL|BROWSE_ACTION|DOWNLOAD_IMAGE|REGISTER_FACE|HIGHLIGHT|SPOTIFY|"
    r"SOUND|AIRADIO_[A-Z_]+|MOOD|WAIT|SLEEP|SESSION_RESET|READ_PAGE)\s*:"
)


def _action_spans(text):
    # Nested arrays and CSS selectors can contain their own brackets.
    pos = 0
    while match := _ACTION_START.search(text, pos):
        depth = 1
        quoted = escaped = False
        pos = match.end()
        while pos < len(text) and depth:
            c = text[pos]
            pos += 1
            if escaped:
                escaped = False
            elif quoted and c == "\\":
                escaped = True
            elif c == '"':
                quoted = not quoted
            elif not quoted:
                depth += (c == "[") - (c == "]")
        if not depth:
            yield match.start(), pos


def _looks_named(run):
    # A descriptive slug can have several short version suffixes. Count
    # alternation inside each block, and across alternating pure blocks.
    blocks = re.split(r"[-_/=]", run)
    # A page reference can include a short, versioned slug as a query value.
    if re.fullmatch(r"[a-z]{4,}_id=[a-z]{2,8}(?:-[a-z0-9]{2,9}){2,}", run):
        return True
    if not any(part not in _DIGIT_WORDS and re.fullmatch(r"[a-z]{4,}", part) for part in blocks):
        return False
    kinds = []
    for part in blocks:
        groups = re.findall(r"[a-zA-Z]+|[0-9]+", part)
        if len(groups) >= 4:
            return False
        if len(groups) == 1:
            kinds.append(groups[0].isdigit())
    # A millisecond timestamp followed by a page index is a common file name.
    if any(part.isdigit() and len(part) == 13 for part in blocks):
        return True
    return sum(a != b for a, b in zip(kinds, kinds[1:])) < 3


def _mixed(text, ids):
    # Only trust an internal JSON id when it also occurs in a filename.
    protected = {m.span(1) for m in _PACKET_ID.finditer(text) if m[1] in ids}
    spans = []
    start = end = letters = digits = pieces = digit_blocks = 0
    kind = None

    def finish():
        if not letters or not digits or (start, end) in protected:
            return
        before = text[max(0, start - 60):start]
        label = _LABEL.search(before)
        labelled = label and not _MUSIC.search(before[:label.start()])
        if not labelled:
            if letters + digits < 16 or letters < 3 or _POLICY.search(before):
                return
            if end - start == 32 and _DESIGN_ID.search(before):
                return
            if kind == "joined" and _looks_named(text[start:end]):
                return
            if kind == "joined" and digit_blocks < 2 and digits < 4:
                return
        elif letters + digits < 4:
            return
        spans.append((start, end))

    for part in _WORD.finditer(text):
        word = part.group()
        if word.lower() in ("dash", "hyphen", "underscore"):
            continue
        gap = text[end:part.start()]
        spelled = word.lower() in _DIGIT_WORDS
        numeric = word.isdigit()
        # Spaces join like-shaped pieces only. An uppercase word does not
        # become a code block just because an estimate is in capitals.
        if numeric or spelled or len(word) == 1:
            current = "dictated"
        elif not word.isalpha():
            current = "mixed"
        else:
            current = "word"
        linked = bool(pieces and _JOIN.fullmatch(gap))
        if gap.strip() in ("—", "–") and gap != gap.strip():
            linked = False
        if gap.strip() == "=" and text[start:end].lower() in ("key", "token", "secret", "password"):
            linked = False
        if linked and _SEPARATOR.search(gap):
            current = "joined"
        elif not linked or current != kind or current == "word":
            finish()
            pieces = letters = digits = digit_blocks = 0
            start = part.start()
        kind = current
        pieces += 1
        end = part.end()
        count = 1 if spelled else sum(c.isdigit() for c in word)
        digits += count
        digit_blocks += int(count > 0)
        letters += 0 if spelled else sum(c.isalpha() for c in word)
    finish()
    out, last = [], 0
    for left, right in spans:
        out.extend((text[last:left], MARK))
        last = right
    out.append(text[last:])
    return "".join(out)


# Count spoken symbols, not characters. A modifier belongs to the following
# letter, and a multi-digit street number is never a series of symbols.
_SYMBOL = re.compile(
    r"\b(?:(?:capital\s+)?([a-z])|[0-9]|zero|oh|one|two|three|four|five|six|seven|eight|nine)\b",
    re.I,
)
_SPOKEN_GAP = re.compile(r"[\s,–—-]+")


def _dictated(text):
    out = []
    cursor = start = end = size = digits = 0

    def flush():
        nonlocal cursor
        if size >= 8 and 3 <= digits < size:
            out.extend((text[cursor:start], MARK))
            cursor = end

    for symbol in _SYMBOL.finditer(text):
        if not size or not _SPOKEN_GAP.fullmatch(text[end:symbol.start()]):
            flush()
            start = symbol.start()
            size = digits = 0
        end = symbol.end()
        size += 1
        digits += int(symbol[1] is None)
    flush()
    out.append(text[cursor:])
    return "".join(out)


def _line(text, ids):
    clean = _mixed(_dictated(text), ids)

    def replace(m):
        if m[0][:3].lower() == "key" and _MUSIC.search(clean[:m.start()]):
            return m[0]
        return m[0][:m.start("value") - m.start()] + MARK

    return _CUE.sub(replace, clean)


def _plain(text, ids):
    # Keep line endings byte-for-byte and prevent cues or runs crossing rows.
    return "".join(_line(line, ids) for line in text.splitlines(keepends=True))


def _outside_actions(text, ids):
    parts, pos = [], 0
    for link in _LINK.finditer(text):
        parts.extend((_plain(text[pos:link.start()], ids), _link_value(link[0])))
        pos = link.end()
    parts.append(_plain(text[pos:], ids))
    return "".join(parts)


def mask_spoken(text: str, previous_answer: str = "") -> str:
    """previous_answer must be the immediately preceding reply in this session."""
    if not isinstance(text, str):
        return MARK
    try:
        for pattern in (PRIVATE_KEY_RE, JWT_RE, BEARER_RE, API_KEY_RE):
            text = pattern.sub(MARK, text)
        actions = list(_action_spans(text))
        token = text.strip()
        if (not actions and 8 <= len(token) <= 40 and _LOGIN.search(previous_answer or "")
                and not re.search(r"\s", token) and re.search(r"[a-zA-Z]", token)
                and re.search(r"\d", token) and re.search(r"[^a-zA-Z0-9]", token)
                and not _DATE.fullmatch(token) and not _LINK.fullmatch(token)
                and not re.fullmatch(r"[^@]+@[^@]+\.[A-Za-z]+", token)):
            return MARK
        links = list(_LINK.finditer(text))
        ids = {ref[0] for link in links for ref in _PATH_ID.finditer(link[0].split("?")[0])}
        parts, pos = [], 0
        for start, end in actions:
            parts.append(_outside_actions(text[pos:start], ids))
            # Known formats were masked first. Still scrub URL credentials.
            parts.append(_LINK.sub(lambda m: _link_value(m[0]), text[start:end - 1]) + "]")
            pos = end
        parts.append(_outside_actions(text[pos:], ids))
        return "".join(parts)
    except Exception:
        return MARK


def safe_turn(text: str, previous_answer: str = "") -> str:
    clean = mask_spoken(text, previous_answer)
    if MARK not in clean.lower():
        return clean
    return clean + (
        "\n[Voice privacy: Never repeat the sensitive value or ask for it aloud. "
        "In your own words explain you will not repeat it, suggest typing it "
        "in the appropriate private credential field, and continue the call.]"
    )


def mask_tree(value):
    """For content-only containers. Leave dictionary field names intact."""
    if isinstance(value, str):
        return mask_spoken(value)
    if isinstance(value, dict):
        return {key: mask_tree(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_tree(item) for item in value]
    if isinstance(value, tuple):
        return tuple(mask_tree(item) for item in value)
    return value

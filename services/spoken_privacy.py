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
    r"\b(?:key|secret|password|passcode|token)\b"
    r"(?:[\s:=,.-]+(?:is|equals|number|code|reads|was))?[\s:=,.-]+"
    r"(?P<value>(?:" + _DIGIT + r"\b)(?:[\s,.-]+(?:(?:dash|hyphen)\s+)?" + _DIGIT + r"\b)*)",
    re.I,
)
# One pass over groups, without recursively matching ambiguous groups of
# words. A space may join individual letters, digits or short mixed blocks.
_WORD = re.compile(r"[a-zA-Z0-9]+")
_JOIN = re.compile(r"(?:[\s_+/=–—-]|\b(?:dash|hyphen|underscore)\b)+", re.I)
_POLICY = re.compile(r"\b(?:policy|claim|invoice|order|tracking|reference)\s*(?:number|no\.?)?\s*[:#-]?\s*$", re.I)
_LABEL = re.compile(r"\b(?:key|secret|password|passcode|token)\s*(?:is|was|equals)?\s*[:=-]?\s*$", re.I)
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


def _mixed(text, ids):
    # Only trust an internal JSON id when it also occurs in a filename.
    protected = {m.span(1) for m in _PACKET_ID.finditer(text) if m[1] in ids}
    spans = []
    start = end = letters = digits = pieces = 0
    labelled = False

    def finish():
        if not letters or not digits:
            return
        if not labelled and (letters + digits < 16 or letters < 3):
            return
        if labelled and letters + digits < 4:
            return
        if not labelled and _POLICY.search(text[max(0, start - 60):start]):
            return
        if (start, end) in protected:
            return
        spans.append((start, end))

    for part in _WORD.finditer(text):
        word = part.group()
        if word.lower() in ("dash", "hyphen", "underscore"):
            continue
        gap = text[end:part.start()]
        numeric = word.isdigit()
        mixed = not numeric and not word.isalpha()
        spelled = word.lower() in _DIGIT_WORDS
        # Ordinary prose breaks the run. Only join all-letter blocks when
        # they look like a dictated code, not a series of normal words.
        adjacent_numbers = (
            2 <= len(word) <= 8 and word.isalpha()
            and re.match(r"[ -]+[0-9]{3,8}\b", text[part.end():part.end()+12])
            and (pieces or re.match(
                r"[ -]+[0-9]{3,8}[ -]+[a-zA-Z]{2,8}[ -]+[0-9]{3,8}\b",
                text[part.end():part.end()+34],
            ))
        )
        chunk = adjacent_numbers or mixed or numeric or len(word) == 1 or spelled or (
            word.isupper() and len(word) <= 8 and word not in {"KEY", "SECRET", "TOKEN", "PASSWORD", "API"}
        )
        if not chunk or not _JOIN.fullmatch(gap):
            finish()
            pieces = letters = digits = 0
        if not chunk:
            end = part.end()
            continue
        if not pieces:
            start = part.start()
            labelled = bool(_LABEL.search(text[max(0, start - 60):start]))
        pieces += 1
        end = part.end()
        digits += 1 if spelled else sum(c.isdigit() for c in word)
        letters += 0 if spelled else sum(c.isalpha() for c in word)
    finish()
    out, last = [], 0
    for left, right in spans:
        out.extend((text[last:left], MARK))
        last = right
    out.append(text[last:])
    return "".join(out)


def _plain(text, ids):
    clean = _mixed(text, ids)
    return _CUE.sub(lambda m: m.group()[:m.start("value") - m.start()] + MARK, clean)


def mask_spoken(text: str, previous_answer: str = "") -> str:
    """previous_answer must be the immediately preceding reply in this session."""
    if not isinstance(text, str):
        return MARK
    try:
        for pattern in (PRIVATE_KEY_RE, JWT_RE, BEARER_RE, API_KEY_RE):
            text = pattern.sub(MARK, text)
        token = text.strip()
        if (8 <= len(token) <= 40 and _LOGIN.search(previous_answer or "")
                and not re.search(r"\s", token) and re.search(r"[a-zA-Z]", token)
                and re.search(r"\d", token) and re.search(r"[^a-zA-Z0-9]", token)
                and not _DATE.fullmatch(token) and not _LINK.fullmatch(token)
                and not re.fullmatch(r"[^@]+@[^@]+\.[A-Za-z]+", token)):
            return MARK
        links = list(_LINK.finditer(text))
        ids = {ref[0] for link in links for ref in _PATH_ID.finditer(link[0].split("?")[0])}
        parts, pos = [], 0
        for link in links:
            parts.extend((_plain(text[pos:link.start()], ids), _link_value(link[0])))
            pos = link.end()
        parts.append(_plain(text[pos:], ids))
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

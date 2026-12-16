"""Suno prompt/style/title artist & real-song-name rewrite guard (host 074 / 080 / 093 / 096).

Policy (`songs-never-blocked-on-licences`, Mike 2026-12-14):
- NEVER refuse or block a song request.
- NEVER submit real artist/band names, unmistakable real song titles, or
  "like / parody of / in the style of <name>" attribution phrases to Suno
  (they cause upstream Suno generation failures). Describe genre, era,
  tempo, instruments, vocal style, and mood instead.

This module is pure Python (stdlib only). It decodes HTML entities, normalizes
Unicode obfuscation (NFKC fullwidth/compatibility forms, NFKD accent folding,
zero-width / Unicode `Cf` format chars, and spaced-out single-letter artist/song
evasions), rewrites fields in place within single-line scope, cleans up orphan
punctuation/commas/empty quote pairs/dangling conjunctions, falls back to a safe
default description if stripping empties a non-empty style or sole prompt, and
returns structured removal records plus an agent-readable note.

Scope note: this is a curated partial heuristic guard (framing phrases +
"X by Y" attribution pattern + curated artist/band list + curated unmistakable
song-title list), NOT an exhaustive global music-catalog detector. Everyday
English phrases ("in the end", "let it be", "one more time", "country roads",
"queen size bed", "a drake duck", "swift river current", etc.) are intentionally
excluded to avoid false positives on original lyrics and descriptions.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field

DEFAULT_STYLE_FALLBACK = "upbeat original production"

# Curated unambiguous real artist / band names (case-insensitive boundary match).
# Single ordinary English words that happen to be artist names ("queen", "future",
# "prince", "journey", "oasis", "blur", "pink", "rush", "kiss", "tool", "muse",
# "beck", "cher", "sting", "seal", "slayer") are intentionally kept out of this
# direct list and handled in _CONTEXTUAL_ARTIST_WORDS below.
_DIRECT_ARTIST_NAMES: tuple[str, ...] = (
    # Pop / R&B / Soul icons
    "britney spears",
    "britney",
    "taylor swift",
    "beyonce",
    "rihanna",
    "adele",
    "madonna",
    "lady gaga",
    "ariana grande",
    "justin bieber",
    "justin timberlake",
    "katy perry",
    "miley cyrus",
    "selena gomez",
    "demi lovato",
    "christina aguilera",
    "jennifer lopez",
    "shakira",
    "celine dion",
    "mariah carey",
    "whitney houston",
    "janet jackson",
    "michael jackson",
    "elvis presley",
    "frank sinatra",
    "stevie wonder",
    "aretha franklin",
    "marvin gaye",
    "ray charles",
    "james brown",
    "the weeknd",
    "bruno mars",
    "ed sheeran",
    "billie eilish",
    "dua lipa",
    "olivia rodrigo",
    "sabrina carpenter",
    "chappell roan",
    "lana del rey",
    "harry styles",
    "shawn mendes",
    "charlie puth",
    "sam smith",
    "the chainsmokers",
    "backstreet boys",
    "nsync",
    "*nsync",
    "spice girls",
    "destiny's child",
    "one direction",
    "bts",
    "blackpink",
    "frank ocean",
    "sza",
    # Hip-hop / Rap / Latin
    "drake",
    "eminem",
    "kanye west",
    "kanye",
    "kendrick lamar",
    "kendrick",
    "snoop dogg",
    "dr. dre",
    "dr dre",
    "jay-z",
    "jay z",
    "tupac",
    "2pac",
    "notorious b.i.g.",
    "notorious big",
    "biggie smalls",
    "50 cent",
    "lil wayne",
    "lil uzi vert",
    "lil nas x",
    "nicki minaj",
    "cardi b",
    "megan thee stallion",
    "doja cat",
    "travis scott",
    "post malone",
    "playboi carti",
    "j. cole",
    "j cole",
    "asap rocky",
    "a$ap rocky",
    "tyler, the creator",
    "tyler the creator",
    "mac miller",
    "juice wrld",
    "xxxtentacion",
    "ice cube",
    "wu-tang clan",
    "outkast",
    "beastie boys",
    "bad bunny",
    "peso pluma",
    "pitbull",
    "daddy yankee",
    # Rock / Metal / Alternative / Classic Rock
    "the beatles",
    "beatles",
    "the rolling stones",
    "rolling stones",
    "led zeppelin",
    "pink floyd",
    "fleetwood mac",
    "the eagles",
    "ac/dc",
    "acdc",
    "guns n' roses",
    "guns n roses",
    "aerosmith",
    "bon jovi",
    "van halen",
    "def leppard",
    "lynyrd skynyrd",
    "creedence clearwater revival",
    "tom petty",
    "bob marley",
    "bob dylan",
    "bruce springsteen",
    "david bowie",
    "elton john",
    "billy joel",
    "paul mccartney",
    "john lennon",
    "freddie mercury",
    "kurt cobain",
    "u2",
    "coldplay",
    "radiohead",
    "arctic monkeys",
    "the strokes",
    "the killers",
    "tame impala",
    "the cure",
    "the smiths",
    "depeche mode",
    "talking heads",
    "nirvana",
    "pearl jam",
    "soundgarden",
    "alice in chains",
    "foo fighters",
    "green day",
    "blink-182",
    "linkin park",
    "red hot chili peppers",
    "rage against the machine",
    "system of a down",
    "metallica",
    "megadeth",
    "iron maiden",
    "black sabbath",
    "ozzy osbourne",
    "pantera",
    "slipknot",
    "deftones",
    "rammstein",
    "nickelback",
    "imagine dragons",
    "maroon 5",
    "twenty one pilots",
    "fall out boy",
    "my chemical romance",
    "paramore",
    "evanescence",
    "weezer",
    # Country
    "johnny cash",
    "dolly parton",
    "willie nelson",
    "garth brooks",
    "shania twain",
    "tim mcgraw",
    "carrie underwood",
    "keith urban",
    "chris stapleton",
    "luke combs",
    "morgan wallen",
    "zach bryan",
    "jelly roll",
    "hank williams",
    "waylon jennings",
    "george strait",
    "alan jackson",
    "blake shelton",
    "miranda lambert",
    # Electronic / Score
    "daft punk",
    "deadmau5",
    "skrillex",
    "calvin harris",
    "david guetta",
    "avicii",
    "tiesto",
    "marshmello",
    "martin garrix",
    "zedd",
    "hans zimmer",
)

# Single-word artist/band names that are also common English words — only matched
# when paired with musical/attribution cues (e.g. "by Queen", "like Prince",
# "Queen style", "Future type beat").
_CONTEXTUAL_ARTIST_WORDS: tuple[str, ...] = (
    "queen",
    "future",
    "prince",
    "journey",
    "oasis",
    "blur",
    "pink",
    "rush",
    "kiss",
    "tool",
    "muse",
    "beck",
    "cher",
    "sting",
    "seal",
    "slayer",
)

# Curated unmistakable real song titles (case-insensitive boundary match).
# Everyday English phrases ("in the end", "let it be", "one more time",
# "country roads", "closer", "happy", "stay", "sorry", "toxic", etc.) are
# intentionally EXCLUDED to avoid false positives.
_REAL_SONG_TITLES: tuple[str, ...] = (
    "hit me baby one more time",
    "...baby one more time",
    "baby one more time",
    "bohemian rhapsody",
    "hotel california",
    "stairway to heaven",
    "smells like teen spirit",
    "sweet child o' mine",
    "sweet child o mine",
    "billie jean",
    "hey jude",
    "back in black",
    "enter sandman",
    "master of puppets",
    "still d.r.e.",
    "rolling in the deep",
    "old town road",
    "despacito",
    "uptown funk",
    "wonderwall",
    "mr. brightside",
    "mr brightside",
    "don't stop believin'",
    "don't stop believin",
    "dont stop believin",
    "livin' on a prayer",
    "sweet home alabama",
    "take me home, country roads",
    "seven nation army",
    "welcome to the jungle",
    "eye of the tiger",
    "never gonna give you up",
    "viva la vida",
    "karma police",
    "californication",
    "gangnam style",
    "sicko mode",
    "harder better faster stronger",
    "gangsta's paradise",
    "blinding lights",
    "shape of you",
    "shake it off",
    "thrift shop",
    "lose yourself",
)

# Horizontal non-alphanumeric separator between words of a curated artist/song
# name (strictly single-line: never crosses \n). Matches spaces/tabs, Unicode
# dashes (- – — ‑), underscores, slashes, dots, parens/brackets, and an
# optional possessive 's between words (e.g. "Britney – Spears", "Britney—Spears",
# "Britney/Spears", "Britney.Spears", "(Britney) Spears", "Britney's Spears",
# "Britney-Spears", "britney_spears").
_WORD_SEP = r"(?:(?:['’]s)?[ \t\-\u2010-\u2015_/.()\[\]]+)"

# First tokens of 2-word band/stage names that should NOT be inverted without a
# comma (avoids accidental English pairs like "day green" or "jam pearl").
_NON_PERSON_REVERSAL_PREFIXES: frozenset[str] = frozenset({
    "the", "green", "black", "iron", "led", "pink", "pearl", "foo", "ice",
    "bad", "daft", "talking", "rolling", "arctic", "imagine", "tame", "maroon",
    "backstreet", "spice", "one", "beastie", "50", "dr.", "dr", "j.", "j",
    "lil", "asap", "a$ap", "peso", "daddy", "van", "def", "bon", "jelly",
    "depeche", "linkin", "destiny's", "notorious", "biggie", "juice", "playboi",
    "doja", "cardi", "jay", "snoop", "lynyrd", "fleetwood",
})


def _escape_phrase(phrase: str) -> str:
    """Escape a curated phrase while matching horizontal non-alphanumeric
    separators (spaces, dashes, underscores, slashes, dots, parens, possessive)
    within a single line."""
    parts = phrase.split()
    return _WORD_SEP.join(re.escape(p) for p in parts)


def _concatenated_multiword_patterns(phrases: tuple[str, ...]) -> list[str]:
    """Generate spaceless forms of multi-word curated artist/song names (e.g.
    'britneyspears', 'taylorswift', 'entersandman') so zero-width chars placed
    BETWEEN words ('Britney\\u200bSpears' -> 'BritneySpears') and deliberate
    concatenated spellings strip cleanly."""
    out: list[str] = []
    seen: set[str] = set()
    for phrase in phrases:
        parts = phrase.split()
        if len(parts) < 2:
            continue
        compact = re.sub(r"[^a-z0-9]", "", phrase.lower())
        if len(compact) >= 6 and compact not in seen:
            seen.add(compact)
            out.append(re.escape(compact))
    return out


def _reversed_last_first_patterns(names: tuple[str, ...]) -> list[str]:
    """Generate 'Last, First' (and comma-less 'Last First' for person names)
    regex fragments for 2-word artist names (e.g. 'Spears, Britney',
    'Spears Britney', 'Swift, Taylor', 'Swift Taylor')."""
    out: list[str] = []
    for name in names:
        parts = name.split()
        if len(parts) != 2:
            continue
        first, last = parts
        if first.lower() == "the":
            continue
        if first.lower() in _NON_PERSON_REVERSAL_PREFIXES:
            out.append(rf"{re.escape(last)}[ \t]*,[ \t]*{re.escape(first)}")
        else:
            out.append(rf"{re.escape(last)}(?:[ \t]*,[ \t]*|{_WORD_SEP}){re.escape(first)}")
    return out


# Map of single-token known artist first names -> known surnames (e.g.
# "britney" -> {"spears"}, "kanye" -> {"west"}) so if a lone surname sits
# immediately adjacent to a stripped first name across arbitrary punctuation
# (e.g. "(Britney) Spears", "Britney's Spears", "Britney!!! Spears"), the
# trailing surname token is consumed along with it.
_FIRST_TO_SURNAMES: dict[str, set[str]] = {}
for _artist_name in _DIRECT_ARTIST_NAMES:
    _parts = _artist_name.split()
    if len(_parts) == 2 and _parts[0].lower() not in _NON_PERSON_REVERSAL_PREFIXES:
        _FIRST_TO_SURNAMES.setdefault(_parts[0].lower(), set()).add(_parts[1].lower())

_DIRECT_ARTIST_PATTERNS: list[str] = sorted(
    [_escape_phrase(n) for n in _DIRECT_ARTIST_NAMES]
    + _reversed_last_first_patterns(_DIRECT_ARTIST_NAMES)
    + _concatenated_multiword_patterns(_DIRECT_ARTIST_NAMES),
    key=len,
    reverse=True,
)
_ALL_KNOWN_ARTISTS_ALT = "|".join(
    sorted(
        [_escape_phrase(n) for n in (set(_DIRECT_ARTIST_NAMES) | set(_CONTEXTUAL_ARTIST_WORDS))]
        + _reversed_last_first_patterns(_DIRECT_ARTIST_NAMES)
        + _concatenated_multiword_patterns(_DIRECT_ARTIST_NAMES),
        key=len,
        reverse=True,
    )
)
_DIRECT_ARTISTS_ALT = "|".join(_DIRECT_ARTIST_PATTERNS)
_CONTEXTUAL_ARTISTS_ALT = "|".join(
    _escape_phrase(n) for n in sorted(_CONTEXTUAL_ARTIST_WORDS, key=len, reverse=True)
)
_SONG_TITLES_ALT = "|".join(
    sorted(
        [_escape_phrase(t) for t in _REAL_SONG_TITLES]
        + _concatenated_multiword_patterns(_REAL_SONG_TITLES),
        key=len,
        reverse=True,
    )
)

# Precomputed spaceless lookup (longest-first) for spaced-out single-letter evasion
# such as "B r i t n e y S p e a r s" or "E n t e r S a n d m a n".
# Only entries with >= 5 alnum chars are included here so short words cannot match
# accidental letter runs.
_SPACELESS_TARGETS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        {
            (re.sub(r"[^a-z0-9]", "", name.lower()), name)
            for name in (*_DIRECT_ARTIST_NAMES, *_REAL_SONG_TITLES)
            if len(re.sub(r"[^a-z0-9]", "", name.lower())) >= 5
        },
        key=lambda item: len(item[0]),
        reverse=True,
    )
)

# Matches runs of >= 5 single letters separated by horizontal spaces (e.g.
# "B r i t n e y S p e a r s" or "D r a k e"). Only rewritten when the collapsed
# run matches an entry in _SPACELESS_TARGETS.
_SPACED_LETTERS_RUN_RE = re.compile(
    r"(?<![A-Za-z])[A-Za-z](?:[ \t]+[A-Za-z]){4,}(?![A-Za-z])"
)

# Waterfowl context guard for direct "drake" matches (host 080 / 096):
# keeps "drake the duck", "a drake duck", "drake and duck pond", and
# "mallard drake" intact while "Drake Diss Track", "sounds like Drake",
# "Hotline by Drake", and "Drake type beat" remain fully caught.
_WATERFOWL_CONTEXT_RE = re.compile(
    r"\b(?:duck|ducks|duckling|ducklings|mallard|mallards|waterfowl|bird|birds|pond|geese|goose|swan|quack|feathers)\b",
    re.IGNORECASE,
)

# Clause-safe fragment: accepts abbreviations like "Mr.", "Dr.", "B.I.G.", "J."
# without breaking on their internal dot, while stopping at clause separators
# (comma, semicolon, newline, parens, brackets, pipe) or sentence-ending period,
# or topic prepositions ("about", "for", "with lyrics") in sentence prompts.
# All whitespace matching stays within a single line (`[ \t]`, never across `\n`).
_ABBREV_OR_CHAR = r"(?:(?:Mr|Dr|Ms|Mrs|St|Jr|Sr|B\.I\.G|D\.R\.E|[A-Za-z])\.|[^,;\r\n.|()\[\]])"
_STOP_AHEAD = r"(?=[,;\r\n|()\[\]]|\.(?:[ \t]|$)|[ \t]+(?:about|for|with[ \t]+lyrics|featuring|feat\.?|ft\.?)\b|$)"
_CLAUSE_TARGET = rf"(?:(?![ \t]+(?:about|for|with[ \t]+lyrics)\b){_ABBREV_OR_CHAR})+?"

# Generic single words that should NOT trigger `like <CapitalizedWord>` when
# someone writes e.g. "Like Rock, energetic" or "Like Summer, sunny pop".
_NON_ARTIST_GENERIC_WORDS: frozenset[str] = frozenset({
    "rock", "pop", "jazz", "blues", "country", "rap", "hip", "metal", "punk",
    "folk", "indie", "soul", "funk", "disco", "reggae", "ska", "gospel",
    "classical", "electronic", "techno", "house", "trance", "ambient", "lofi",
    "grunge", "emo", "swing", "latin", "salsa", "bossa", "acoustic", "electric",
    "summer", "winter", "spring", "autumn", "fall", "rain", "thunder", "fire",
    "water", "sunshine", "midnight", "morning", "night", "day", "home", "life",
    "love", "dream", "magic", "gold", "silver", "velvet", "crystal", "neon",
    "vintage", "retro", "modern", "classic", "heavy", "soft", "fast", "slow",
})

# Passive/action words before "by" that indicate normal English rather than
# "<Song Title> by <Artist Name>" (e.g. "Powered by Foam", "Standing by My Truck").
_NON_SONG_BEFORE_BY: frozenset[str] = frozenset({
    "made", "built", "written", "powered", "driven", "backed", "led", "fueled",
    "created", "produced", "designed", "crafted", "forged", "run", "owned",
    "standing", "sitting", "waiting", "walking", "driving", "passing", "going",
    "living", "working", "flying", "rolling", "drifting", "floating", "side",
    "step", "day", "one", "bit", "hand", "piece", "word", "line", "inch",
})

# Generic words after "by" that are not artist names in Title-Case "X by Y".
_NON_ARTIST_AFTER_BY: frozenset[str] = frozenset({
    "hand", "design", "chance", "accident", "heart", "night", "day", "dawn",
    "dusk", "noon", "midnight", "myself", "yourself", "ourselves", "themselves",
    "me", "you", "us", "them", "him", "her", "foam", "fire", "water", "wind",
    "steam", "solar", "faith", "grace", "force", "default", "law", "nature",
})

# ── Pass 1: Framing phrases (strictly single-line via [ \t]) ─────────────────

# 1a. Parody/cover/remake/remix/tribute phrases (strip entire framing clause,
# including optional "by <Artist>").
_PARODY_OR_COVER_RE = re.compile(
    rf"\b(?:a[ \t]+)?(?:parody|cover|remake|remix|rework|rendition|version)[ \t]+of[ \t]+"
    rf"{_CLAUSE_TARGET}(?:[ \t]+by[ \t]+{_CLAUSE_TARGET})?{_STOP_AHEAD}",
    re.IGNORECASE | re.MULTILINE,
)

_TRIBUTE_TO_RE = re.compile(
    rf"\b(?:a[ \t]+)?tribute[ \t]+to[ \t]+{_CLAUSE_TARGET}{_STOP_AHEAD}",
    re.IGNORECASE | re.MULTILINE,
)

# 1b. "in the style of <Name>", "style of <Name>", "inspired by <Name>",
# "influenced by <Name>", "reminiscent of <Name>", "similar to <Name>",
# "channeling <Name>", "sung by <Name>", "performed by <Name>", "voice of <Name>".
_IN_STYLE_OF_RE = re.compile(
    rf"\b(?:(?:in[ \t]+)?the[ \t]+style[ \t]+of|style[ \t]+of|inspired[ \t]+by|influenced[ \t]+by|"
    rf"reminiscent[ \t]+of|similar[ \t]+to|channeling|impersonat(?:e|ing)|"
    rf"voice[ \t]+of|sung[ \t]+by|performed[ \t]+by)[ \t]+{_CLAUSE_TARGET}{_STOP_AHEAD}",
    re.IGNORECASE | re.MULTILINE,
)

# 1c. "sounds like <KnownArtist>" / "like <KnownArtist>" (case-insensitive, single-line).
# Chained artists ("sounds like Eminem and Beyonce") are consumed cleanly in _strip_regex
# via consume_chained_artists=True so the regex stays compact and fast to compile.
_LIKE_KNOWN_ARTIST_RE = re.compile(
    rf"\b(?:sounds?[ \t]+like|sound[ \t]+like|like)[ \t]+"
    rf"(?:{_ALL_KNOWN_ARTISTS_ALT})(?:['’]s)?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_CHAINED_ARTIST_CONT_RE = re.compile(
    rf"(?:[ \t]*,[ \t]*(?:and|or)?[ \t]*|[ \t]+(?:and|or|&)[ \t]+)"
    rf"(?:{_ALL_KNOWN_ARTISTS_ALT})(?:['’]s)?(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# 1d. "sounds like <ProperName>" / "like <ProperName>" (case-sensitive proper noun,
# single-line so lowercase English like "feels like summer" is untouched, while
# unknown capitalized artists like "sounds like Jelly Roll" are stripped).
_PROPER_WORD = r"(?:[A-Z][A-Za-z0-9'&/*.-]*)"
_PROPER_NAME = rf"{_PROPER_WORD}(?:[ \t]+(?:(?:the|of|and|&|n'|n|de|del|la)[ \t]+)?{_PROPER_WORD}){{0,3}}"
_LIKE_PROPER_RE = re.compile(
    rf"\b(?:[Ss]ounds?[ \t]+like|[Ss]ound[ \t]+like|[Ll]ike)[ \t]+(?P<name>{_PROPER_NAME})(?![A-Za-z0-9])"
)

# 1e. "<Artist> type beat" / "<KnownArtist>-style" / "<KnownArtist> style/vibe/sound".
_TYPE_BEAT_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:{_PROPER_NAME}|{_ALL_KNOWN_ARTISTS_ALT})[ \t]+type[ \t]+beat\b",
    re.IGNORECASE,
)

_KNOWN_ARTIST_QUALIFIED_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:{_ALL_KNOWN_ARTISTS_ALT})(?:[ \t]*[-–—_][ \t]*|[ \t]+)"
    rf"(?:style|styled|vibe|vibes|sound|vocals?|guitar|flow|type)(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# 1f. "feat. <Artist>" / "ft. <Artist>" / "featuring <Artist>" (with optional parens).
_FEATURING_RE = re.compile(
    rf"(?:[\(\[][ \t]*)?\b(?:feat\.?|ft\.?|featuring)[ \t]+{_CLAUSE_TARGET}(?:[ \t]*[\)\]])?{_STOP_AHEAD}",
    re.IGNORECASE | re.MULTILINE,
)

# ── Pass 2: "X by Y" attribution patterns (strictly single-line via [ \t]) ───

# 2a. Quoted title by Artist: `"Baby One More Time" by Britney Spears`
_QUOTED_BY_ARTIST_RE = re.compile(
    rf"[\"'][^\"'\r\n]{{2,80}}[\"'][ \t]+by[ \t]+{_CLAUSE_TARGET}{_STOP_AHEAD}",
    re.IGNORECASE | re.MULTILINE,
)

# 2b. Mid-sentence Title-Case `<Song Title> by <KnownArtist>` (single-line only so
# a preceding lyric line in `fullLyrics` is NEVER swallowed).
_TITLE_WORD = r"(?:[A-Z][A-Za-z0-9'&.-]*)"
_TITLE_CONNECTOR = r"(?:of|the|in|on|to|a|an|my|me|you|for|and|or|o'|no|is|it|at|up|out|more|one)"
_TITLE_PHRASE = rf"{_TITLE_WORD}(?:[ \t]+(?:{_TITLE_WORD}|{_TITLE_CONNECTOR})){{0,6}}"
_MID_TITLE_BY_KNOWN_ARTIST_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<song>{_TITLE_PHRASE})[ \t]+[Bb]y[ \t]+(?P<artist>{_ALL_KNOWN_ARTISTS_ALT})(?:['’]s)?(?![A-Za-z0-9])",
)

# 2c. Clause/line-start `<SongPhrase> by <KnownArtist>` (single-line only: `re.MULTILINE`
# anchors `^` to each line start and `[ \t]+` never crosses `\n`, preserving preceding
# lines in `fullLyrics`).
_SONG_BY_KNOWN_ARTIST_RE = re.compile(
    rf"(?:^|(?<=[,;|()\[\]:]))[ \t]*"
    rf"(?P<song>[A-Za-z0-9'\"&/.-]+(?:[ \t]+[A-Za-z0-9'\"&/.-]+){{0,7}})[ \t]+by[ \t]+"
    rf"(?P<artist>{_ALL_KNOWN_ARTISTS_ALT})(?:['’]s)?(?![A-Za-z0-9])",
    re.IGNORECASE | re.MULTILINE,
)

# 2d. Generic Title-Case `<Song Title> by <Title-Case Artist>` for unknown songs
# and unknown artists (e.g. `Take On Me by A-Ha, 80s synth pop`), single-line only,
# guarded against normal English ("Side by Side", "Powered by Foam", "Standing by the River").
_GENERIC_TITLE_BY_ARTIST_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<song>{_TITLE_PHRASE})[ \t]+by[ \t]+(?P<artist>(?:The[ \t]+)?{_PROPER_NAME})(?![A-Za-z0-9])"
)

# ── Pass 3: Curated known artist names & unmistakable real song titles ───────

_DIRECT_ARTIST_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:{_DIRECT_ARTISTS_ALT})(?:['’]s)?(?![A-Za-z0-9])",
    re.IGNORECASE,
)

_CONTEXTUAL_ARTIST_RE = re.compile(
    rf"\b(?:like|style[ \t]+of|sounds?[ \t]+like|by|band|artist|singer|rapper)[ \t]+"
    rf"(?:{_CONTEXTUAL_ARTISTS_ALT})(?:['’]s)?(?![A-Za-z0-9])"
    rf"|(?<![A-Za-z0-9])(?:{_CONTEXTUAL_ARTISTS_ALT})(?:[ \t]*[-–—_][ \t]*|[ \t]+)"
    rf"(?:style|styled|vibe|vibes|sound|band|vocals?|guitar|rap|type)(?![A-Za-z0-9])",
    re.IGNORECASE,
)

_DIRECT_SONG_TITLE_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:{_SONG_TITLES_ALT})(?![A-Za-z0-9])",
    re.IGNORECASE,
)


@dataclass
class SanitizationResult:
    """Result of sanitizing Suno submit inputs."""

    style: str = ""
    prompt: str = ""
    title: str = ""
    lyrics: str = ""
    removed: list[dict[str, str]] = field(default_factory=list)
    sanitized: bool = False
    note: str = ""
    style_fallback_used: bool = False
    prompt_fallback_used: bool = False
    fields: dict[str, str] = field(default_factory=dict)


def _normalize_unicode_obfuscation(text: str) -> str:
    """Decode HTML entities (&nbsp; etc.), NFKC-normalize fullwidth/compatibility
    glyphs, strip Unicode Cf format chars (ZWSP \\u200b, ZWNJ, ZWJ, BOM, soft
    hyphen, bidi marks), and fold combining accent marks (NFKD minus Mn) so
    'Britney Spéars', 'Britney&nbsp;Spears', 'Bri\\u200btney Spears', and
    'Britney\\u200bSpears' all normalize cleanly for matching."""
    unescaped = html.unescape(text)
    nfkc = unicodedata.normalize("NFKC", unescaped)
    no_cf = "".join(ch for ch in nfkc if unicodedata.category(ch) != "Cf")
    nfkd = unicodedata.normalize("NFKD", no_cf)
    return "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")


def _decode_spaced_letter_evasions(text: str) -> str:
    """Replace spaced-out single-letter obfuscations of curated artists/songs
    (e.g. 'B r i t n e y S p e a r s' -> 'britney spears') before regex matching,
    leaving unrelated single-letter sequences completely untouched."""

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        letter_spans = [(m.group(0).lower(), m.start(), m.end()) for m in re.finditer(r"[A-Za-z]", raw)]
        joined = "".join(ch for ch, _, _ in letter_spans)
        for spaceless, canonical in _SPACELESS_TARGETS:
            idx = joined.find(spaceless)
            if idx != -1:
                end_idx = idx + len(spaceless)
                start_pos = letter_spans[idx][1]
                end_pos = letter_spans[end_idx - 1][2]
                prefix = raw[:start_pos]
                suffix = raw[end_pos:]
                return f"{prefix}{canonical}{suffix}"
        return raw

    return _SPACED_LETTERS_RUN_RE.sub(_repl, text)


def _cleanup_text(text: str) -> str:
    """Clean orphan punctuation, commas, empty parens, empty quote pairs, and
    dangling bare conjunctions left behind after stripping matches, while
    preserving intentional multi-line structure."""
    lines = text.splitlines()
    cleaned_lines: list[str] = []
    for line in lines:
        s = line
        # Remove empty/whitespace/punctuation-only quote pairs (e.g. '" " parody' -> 'parody').
        s = re.sub(r'"[\s,;:\-/–—]*"', " ", s)
        s = re.sub(r"“[\s,;:\-/–—]*”", " ", s)
        s = re.sub(r"‘[\s,;:\-/–—]*’", " ", s)
        s = re.sub(r"(?<!\w)'[\s,;:\-/–—]*'(?!\w)", " ", s)
        # Remove empty parentheses/brackets left behind when stripping inner text.
        s = re.sub(r"\(\s*[,;:\-/–—]*\s*\)", " ", s)
        s = re.sub(r"\[\s*[,;:\-/–—]*\s*\]", " ", s)
        # Strip orphan leading/trailing dangling conjunctions left by stripping
        # adjacent artists (e.g. "Eminem and Beyonce" -> " and " -> "",
        # "fast rap, Eminem and Beyonce" -> "fast rap, and" -> "fast rap").
        s = re.sub(r"^[ \t,;:\-/–—]*(?:and|or|&|vs\.?)[ \t]*(?:[,;]|$)", " ", s, flags=re.IGNORECASE)
        s = re.sub(r"(?:^|[,;])[ \t]*(?:and|or|&|vs\.?)[ \t,;:\-/–—]*$", " ", s, flags=re.IGNORECASE)
        s = re.sub(r"[,;][ \t]*(?:and|or|&|vs\.?)[ \t]*[,;]", ", ", s, flags=re.IGNORECASE)
        # Collapse repeated commas/semicolons separated by whitespace.
        s = re.sub(r"[,;]+(?:\s*[,;]+)+", ", ", s)
        # Remove space before punctuation.
        s = re.sub(r"[ \t]+([,;:.!?])", r"\1", s)
        # Ensure single space after comma/semicolon when followed by word char.
        s = re.sub(r"([,;])(?=\S)", r"\1 ", s)
        # Collapse horizontal whitespace.
        s = re.sub(r"[ \t]{2,}", " ", s)
        # Strip leading/trailing orphan separators (keep sentence-ending . ! ?).
        s = re.sub(r"^[\s,;:|/–—\-_]+", "", s)
        s = re.sub(r"[\s,;:|/–—\-_]+$", "", s)
        # Strip standalone bare conjunction if that is all that remains on the line.
        if re.fullmatch(r"(?:and|or|&|vs\.?)", s, flags=re.IGNORECASE):
            s = ""
        # If only punctuation remains on the line, clear it.
        if re.fullmatch(r"[\s.,;:|/–—\-_!?\"'()\[\]“”‘’]*", s):
            s = ""
        cleaned_lines.append(s)

    if len(cleaned_lines) == 1:
        return cleaned_lines[0]
    while cleaned_lines and not cleaned_lines[0]:
        cleaned_lines.pop(0)
    while cleaned_lines and not cleaned_lines[-1]:
        cleaned_lines.pop()
    return "\n".join(cleaned_lines)


def _strip_regex(
    text: str,
    pattern: re.Pattern[str],
    *,
    field_name: str,
    rule: str,
    removed: list[dict[str, str]],
    predicate=None,
    consume_adjacent_surname: bool = False,
    consume_chained_artists: bool = False,
) -> str:
    matches = list(pattern.finditer(text))
    if not matches:
        return text

    out_parts: list[str] = []
    cursor = 0
    for match in matches:
        start, end = match.start(), match.end()
        if start < cursor:
            continue
        if predicate is not None and not predicate(match):
            continue

        matched_raw = text[start:end]

        if consume_chained_artists:
            while True:
                cont = _CHAINED_ARTIST_CONT_RE.match(text, end)
                if not cont:
                    break
                end = cont.end()
            matched_raw = text[start:end]

        # If the match consumed a closing ')' without its opening '(' (e.g.
        # '(Britney) Spears' matching 'Britney) Spears'), consume the matching
        # opening '(' immediately before start so no orphan '(' remains.
        if ")" in matched_raw and "(" not in matched_raw and start > cursor and text[start - 1] == "(":
            start -= 1
            matched_raw = text[start:end]

        # If a known artist first name was matched alone (e.g. 'Britney' in
        # '(Britney)!!! Spears'), also consume an immediately adjacent matching
        # surname token within a small punctuation/space gap on the same line.
        if consume_adjacent_surname:
            base_token = re.sub(r"['’]s$", "", matched_raw.strip().lower())
            surnames = _FIRST_TO_SURNAMES.get(base_token)
            if surnames:
                sur_alt = "|".join(re.escape(s) for s in sorted(surnames, key=len, reverse=True))
                after_m = re.match(
                    rf"[ \t\-\u2010-\u2015_/.()\[\],;:!?]{{0,6}}(?:{sur_alt})(?:['’]s)?(?![A-Za-z0-9])",
                    text[end:],
                    flags=re.IGNORECASE,
                )
                if after_m:
                    end += after_m.end()
                    matched_raw = text[start:end]
                    if ")" in matched_raw and "(" not in matched_raw and start > cursor and text[start - 1] == "(":
                        start -= 1
                        matched_raw = text[start:end]
                else:
                    before_slice = text[cursor:start]
                    before_m = re.search(
                        rf"(?<![A-Za-z0-9])(?:{sur_alt})(?:['’]s)?[ \t\-\u2010-\u2015_/.()\[\],;:!?]{{0,6}}$",
                        before_slice,
                        flags=re.IGNORECASE,
                    )
                    if before_m:
                        start = cursor + before_m.start()
                        matched_raw = text[start:end]

        matched = matched_raw.strip()
        if matched:
            removed.append({"field": field_name, "matched": matched, "rule": rule})
        out_parts.append(text[cursor:start])
        out_parts.append(" ")
        cursor = end

    if cursor == 0 and not out_parts:
        return text
    out_parts.append(text[cursor:])
    return "".join(out_parts)


def _like_proper_predicate(match: re.Match[str]) -> bool:
    name = match.group("name").strip()
    words = [w.strip(".,'\"-").lower() for w in name.split() if w.strip(".,'\"-")]
    if not words:
        return False
    if len(words) == 1 and words[0] in _NON_ARTIST_GENERIC_WORDS:
        return False
    return True


def _generic_by_predicate(match: re.Match[str]) -> bool:
    song = match.group("song").strip()
    artist = match.group("artist").strip()
    song_words = [w.strip(".,'\"-").lower() for w in song.split() if w.strip(".,'\"-")]
    artist_words = [w.strip(".,'\"-").lower() for w in artist.split() if w.strip(".,'\"-")]
    if not song_words or not artist_words:
        return False
    if song_words == artist_words:
        return False
    if song_words[-1] in _NON_SONG_BEFORE_BY:
        return False
    if len(artist_words) == 1 and artist_words[0] in _NON_ARTIST_AFTER_BY:
        return False
    if artist_words[0] in _NON_ARTIST_AFTER_BY:
        return False
    return True


def _direct_artist_predicate(match: re.Match[str]) -> bool:
    token = re.sub(r"['’]s$", "", match.group(0).strip().lower())
    if token == "drake":
        full = match.string
        line_start = full.rfind("\n", 0, match.start()) + 1
        line_end = full.find("\n", match.end())
        if line_end == -1:
            line_end = len(full)
        win_start = max(line_start, match.start() - 40)
        win_end = min(line_end, match.end() + 40)
        window = full[win_start:win_end]
        if _WATERFOWL_CONTEXT_RE.search(window):
            return False
    return True


def _sanitize_field(value: str, *, field_name: str) -> tuple[str, list[dict[str, str]]]:
    if not value or not isinstance(value, str):
        return value or "", []

    removed: list[dict[str, str]] = []
    # Decode HTML entities + normalize Unicode obfuscation (NFKC fullwidth,
    # Cf zero-width strip, NFKD accent folding) and spaced single-letter evasions
    # on the working copy before pattern passes.
    text = _normalize_unicode_obfuscation(value)
    text = _decode_spaced_letter_evasions(text)

    # Pass 1: Whole framing phrases first so we don't leave dangling stubs like
    # "parody of  by " or "in the style of ".
    text = _strip_regex(
        text, _PARODY_OR_COVER_RE, field_name=field_name, rule="framing_phrase", removed=removed
    )
    text = _strip_regex(
        text, _TRIBUTE_TO_RE, field_name=field_name, rule="framing_phrase", removed=removed
    )
    text = _strip_regex(
        text, _IN_STYLE_OF_RE, field_name=field_name, rule="framing_phrase", removed=removed
    )
    text = _strip_regex(
        text, _FEATURING_RE, field_name=field_name, rule="featuring", removed=removed
    )
    text = _strip_regex(
        text, _TYPE_BEAT_RE, field_name=field_name, rule="framing_phrase", removed=removed
    )
    text = _strip_regex(
        text, _KNOWN_ARTIST_QUALIFIED_RE, field_name=field_name, rule="framing_phrase", removed=removed
    )
    text = _strip_regex(
        text,
        _LIKE_KNOWN_ARTIST_RE,
        field_name=field_name,
        rule="framing_phrase",
        removed=removed,
        consume_chained_artists=True,
    )
    text = _strip_regex(
        text,
        _LIKE_PROPER_RE,
        field_name=field_name,
        rule="framing_phrase",
        removed=removed,
        predicate=_like_proper_predicate,
    )

    # Pass 2: "<Song> by <Artist>" attribution patterns (strictly single-line).
    text = _strip_regex(
        text, _QUOTED_BY_ARTIST_RE, field_name=field_name, rule="song_by_artist", removed=removed
    )
    text = _strip_regex(
        text, _MID_TITLE_BY_KNOWN_ARTIST_RE, field_name=field_name, rule="song_by_artist", removed=removed
    )
    text = _strip_regex(
        text, _SONG_BY_KNOWN_ARTIST_RE, field_name=field_name, rule="song_by_artist", removed=removed
    )
    text = _strip_regex(
        text,
        _GENERIC_TITLE_BY_ARTIST_RE,
        field_name=field_name,
        rule="song_by_artist",
        removed=removed,
        predicate=_generic_by_predicate,
    )

    # Pass 3: Remaining curated artist names (direct + contextual) and unmistakable
    # real song titles.
    text = _strip_regex(
        text, _CONTEXTUAL_ARTIST_RE, field_name=field_name, rule="known_artist", removed=removed
    )
    text = _strip_regex(
        text,
        _DIRECT_ARTIST_RE,
        field_name=field_name,
        rule="known_artist",
        removed=removed,
        predicate=_direct_artist_predicate,
        consume_adjacent_surname=True,
    )
    text = _strip_regex(
        text, _DIRECT_SONG_TITLE_RE, field_name=field_name, rule="known_song_title", removed=removed
    )

    if not removed:
        # Byte-for-byte unchanged when nothing matched.
        return value, []

    return _cleanup_text(text), removed


def _build_note(removed: list[dict[str, str]], fallbacks_applied: list[tuple[str, str]]) -> str:
    if not removed:
        return ""
    parts = [f'{r["field"]}: "{r["matched"]}"' for r in removed]
    note = (
        f"Removed artist/song reference(s) before Suno submit ({'; '.join(parts)}). "
        "Describe genre, era, tempo, instruments, and vocal style instead of artist or song names."
    )
    for field_name, fallback_val in fallbacks_applied:
        note += f' Replaced empty {field_name} with "{fallback_val}".'
    return note


def sanitize_suno_payload(
    fields: dict[str, str],
    *,
    fallback_fields: tuple[str, ...] = (),
    fallback_values: dict[str, str] | None = None,
) -> tuple[dict[str, str], SanitizationResult]:
    """Sanitize an arbitrary mapping of Suno text fields (e.g. style, tags,
    prompt, title, fullLyrics, content, description, name, voiceName).

    Never refuses or raises on artist/song matches. For any field listed in
    `fallback_fields` that was non-empty before sanitization and becomes empty
    after stripping, substitutes `fallback_values.get(k, DEFAULT_STYLE_FALLBACK)`.
    """
    cleaned: dict[str, str] = {}
    removed: list[dict[str, str]] = []
    fallbacks_applied: list[tuple[str, str]] = []
    fb_map = fallback_values or {}

    for key, raw_val in fields.items():
        if not isinstance(raw_val, str):
            cleaned[key] = raw_val
            continue
        new_val, rem = _sanitize_field(raw_val, field_name=key)
        removed.extend(rem)
        if key in fallback_fields and raw_val.strip() and not new_val.strip():
            fb = fb_map.get(key, DEFAULT_STYLE_FALLBACK)
            new_val = fb
            fallbacks_applied.append((key, fb))
        cleaned[key] = new_val

    sanitized = bool(removed)
    note = _build_note(removed, fallbacks_applied)
    res = SanitizationResult(
        style=cleaned.get("style", "") or cleaned.get("tags", ""),
        prompt=cleaned.get("prompt", "") or cleaned.get("content", ""),
        title=cleaned.get("title", ""),
        lyrics=cleaned.get("lyrics", "") or cleaned.get("fullLyrics", ""),
        removed=removed,
        sanitized=sanitized,
        note=note,
        style_fallback_used=any(k in ("style", "tags", "content") for k, _ in fallbacks_applied),
        prompt_fallback_used=any(k == "prompt" for k, _ in fallbacks_applied),
        fields=cleaned,
    )
    return cleaned, res


def sanitize_suno_inputs(
    *,
    style: str = "",
    prompt: str = "",
    title: str = "",
    lyrics: str = "",
    has_lyrics_field: bool = False,
) -> SanitizationResult:
    """Rewrite `style`, `prompt`, `title`, and optional `lyrics` to strip
    artist/song references.

    Never refuses or raises on artist/song matches. If stripping empties a
    non-empty `style`, substitutes `DEFAULT_STYLE_FALLBACK`. If stripping
    empties the only non-empty generation input (`prompt` with empty `style`
    and no separate `lyrics` field), substitutes `DEFAULT_STYLE_FALLBACK` into
    `prompt` so the song still submits cleanly.
    """
    orig_style = style or ""
    orig_prompt = prompt or ""
    orig_title = title or ""
    orig_lyrics = lyrics or ""

    new_style, rem_style = _sanitize_field(orig_style, field_name="style")
    new_prompt, rem_prompt = _sanitize_field(orig_prompt, field_name="prompt")
    new_title, rem_title = _sanitize_field(orig_title, field_name="title")
    new_lyrics, rem_lyrics = _sanitize_field(orig_lyrics, field_name="lyrics")

    removed = rem_style + rem_prompt + rem_title + rem_lyrics
    fallbacks_applied: list[tuple[str, str]] = []
    style_fallback_used = False
    prompt_fallback_used = False

    if orig_style.strip() and not new_style.strip():
        new_style = DEFAULT_STYLE_FALLBACK
        style_fallback_used = True
        fallbacks_applied.append(("style", DEFAULT_STYLE_FALLBACK))

    if (
        orig_prompt.strip()
        and not new_prompt.strip()
        and not new_style.strip()
        and not (has_lyrics_field or orig_lyrics.strip())
    ):
        new_prompt = DEFAULT_STYLE_FALLBACK
        prompt_fallback_used = True
        fallbacks_applied.append(("prompt", DEFAULT_STYLE_FALLBACK))

    sanitized = bool(removed)
    note = _build_note(removed, fallbacks_applied)

    return SanitizationResult(
        style=new_style,
        prompt=new_prompt,
        title=new_title,
        lyrics=new_lyrics,
        removed=removed,
        sanitized=sanitized,
        note=note,
        style_fallback_used=style_fallback_used,
        prompt_fallback_used=prompt_fallback_used,
        fields={
            "style": new_style,
            "prompt": new_prompt,
            "title": new_title,
            "lyrics": new_lyrics,
        },
    )

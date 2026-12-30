"""services/biz/questions.py — Onboarding Questions Feed server logic (pledge b8e86763, host 2026-12-30-096).

Design: docs/jambot/onboarding-questions-feed-design.md
Pilot:  docs/jambot/onboarding-questions-feed-pilot-20261224.md (test-dev only, text-only, default-OFF)

Invariants enforced here (never delegated to callers):
  1. Default-OFF + kill switch + pilot allowlist:
     - OFF by default (503 `feed_off`) unless explicitly enabled (`ONBOARDING_FEED_ENABLED=1` or
       `<db_dir>/onboarding-feed.on`) AND NOT turned off (`ONBOARDING_FEED_OFF=1` or `<db_dir>/onboarding-feed.off`)
       AND `store.tenant` is in the pilot allowlist (default: `test-dev`).
     - `.off` always wins over `.on`.
     - Undo / retract (`retract_fact`) STILL works while the feed is off (design §7).
  2. Text-only pilot (host mail 002 & 096):
     - JamDash tap-to-answer is structurally refused (`403 text_only_pilot`) until tap proof exists.
  3. Verified owner proof (host mail 002 + pilot §2 item 4):
     - Reads the operator's read-only verified-owner record per call through `services/biz/verified_owner.verify_phone_proof()`.
     - Proof older than 365 days returns `409 proof_expired` ("ask for owner proof again", never a silent no).
     - Inbound yes timestamped before `verified_at` returns `409 predates_verification`.
  4. One store (`business.db`), append-only:
     - `owner_fact` rows are written via `store.create('owner_fact', ..., route=True)`.
     - Ask history, read-backs, and stored inbound messages live in `activity` (design §7: no `question_ask` table).
  5. Secret refusal BEFORE storage (`422 secret_refused`):
     - API keys/tokens and prose passwords/PINs/bank/card/SSN details are refused before writing anything.
  6. One timeline (`settle`) + single-fact read-back + two-step exact confirmation + thanks-after-yes idle + If-Match.
  7. Renders `<db_dir>/owner-facts-block.md` (`## OWNER FACTS`) atomically after every answer or retraction.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.biz import verified_owner as _vo

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / 'default-schemas/questions/catalog.json'
DEFAULT_PILOT_TENANTS = frozenset({'test-dev'})
READBACK_WINDOW_S = 6 * 3600
PARK_AFTER_ASKS = 3

READBACK = 'I have your {label} as {value}, right?'
EXACT = 'Word for word, is "{value}" your whole {label} and nothing else?'
CONFIRM_ASK_DEFAULT = 'We have {value}. Is that right?'

EMAIL_RX = r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}'
PHONE_RX = r'(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)'
VALUE_RX = {'email': EMAIL_RX, 'phone': PHONE_RX, 'email_or_phone': f'(?:{EMAIL_RX}|{PHONE_RX})'}

CLEAR_YES = frozenset({'yes', 'yep', 'yeah', 'correct', "that's right", "yes that's right", 'yes correct'})
THANKS = frozenset({
    'thanks', 'thank you', 'thx', 'ok', 'okay', 'ok thanks', 'ok thank you', 'okay thanks', 'okay thank you',
}) | frozenset(
    '\U0001f44d' + tone + sign for tone in ('', *map(chr, range(0x1f3fb, 0x1f400))) for sign in ('', '\ufe0f')
)

_STRONG_PW = r'(?:pass ?words?|passwd|pword|pwd|pw|pass ?codes?|pass ?phrases?)'
_SECRET_PATTERNS = [
    # Structured token / key formats (constructed without literal secret prefixes)
    re.compile(r'\b' + 'sk' + r'-(?:ant|proj|live|test)-[A-Za-z0-9_-]{16,}'),
    re.compile(r'\b' + 'aia' + r'_sk_[A-Za-z0-9_-]{16,}'),
    re.compile(r'\b' + 'gh' + r'[pousr]_[A-Za-z0-9]{20,}'),
    re.compile(r'\b' + 'AK' + r'IA[0-9A-Z]{16}\b'),
    re.compile(r'\bBearer\s+ey[A-Za-z0-9._-]{20,}'),
    re.compile(r'-----BEGIN [A-Z ]+PRIVATE KEY-----'),
    # Prose secrets (passwords, PINs, bank routing/account, card numbers, SSN)
    re.compile(r'\b' + _STRONG_PW + r'\b[^\n]{0,60}?(?:\bis\b|\bto\b|[\'\u2019]s\b|[:=]|\s-)\s*\S+', re.I),
    re.compile(r'\b(?:' + _STRONG_PW + r'|pin|log ?in|credentials?|creds)\b[^\n]{0,60}?(?<!\S)(?=\S*\d)\S{4,}', re.I),
    re.compile(r'\b(?:pin|log ?in|creds|credentials?)\b\s*(?:is\b|are\b|[\'\u2019]s\b|[:=])\s*\S+', re.I),
    re.compile(r'\b(?:pin|pass)\b\s*(?:\bis\b|[\'\u2019]s\b|[:=])\s*(?=\S*\d)\S{4,}', re.I),
    re.compile(r'\b(?:wi-?fi|user ?(?:name)?|e-?mail)\b[^\n]{0,60}?\bpass\b\W*(?:is\b\s*)?\w\S{3,}', re.I),
    re.compile(r'\b(routing|account|acct|iban|swift|card|cvv|cvc|ssn|social security)\b[^\n]{0,20}?\d{3,}', re.I),
    re.compile(r'\b(?:\d[ -]?){13,19}\b'),
]

DAYS = 'monday tuesday wednesday thursday friday saturday sunday'
TALK = frozenset((
    'and or but so because since if when while then than also too only just plus '
    'i im we you he she they it me my mine our us your yours his her their them this that these those there here who '
    'which what yes yep yeah no not never none ok thanks thank please sorry let lets '
    'is are was were be been being am isnt arent wasnt werent has have had hasnt havent hadnt do does did done dont '
    'doesnt didnt can cant could will wont would should shall must may might '
    'at to until till before after from near behind now soon today tomorrow daily weekly every hour hours am pm '
    'weekday weekdays weekend weekends phone email website address license licence warranty number year years zip '
    'open opens opened opening close closes closed closing start starts started stop stops stopped move moves moved '
    'change changes changed changing go goes went gone come comes came get gets got give gives gave take takes took '
    'make makes made need needs want wants use uses used run runs ran call calls called text texts texted answer '
    'answers offer offers serve serves sell sells sold selling handle handles fix fixes install installs cleans '
    'builds built charge charges pay pays paid cost costs cover covers accept accepts include includes finances keep '
    'keeps kept put puts see sees saw look looks like likes love loves live lives own owns know knows think thinks '
    'say says said tell tells told ask asks mean means send sends sent leave leaves left leaving retire retires '
    'merge merges buy buys bought named known formerly aka dba spell spells spelt show shows shown list become '
    'becomes became begin begins began deliver delivers provide provides hire hires help helps specialize '
    'specializes care cares last lasts belong belongs switch switches turn turns stay stays ' + DAYS
).split()) | frozenset(d + 's' for d in DAYS.split())
FOLLOWS = frozenset({
    'is', 'are', 'was', 'were', 'isnt', 'arent', 'wasnt', 'has', 'closes', 'closed', 'opens', 'opened', 'moved', 'changed',
}) | frozenset(d + 's' for d in DAYS.split())

STREET = (r'(?:st|street|ave?|avenue|rd|road|blvd|boulevard|dr|drive|ln|lane|ct|court|cir|circle|way|pl|place|pkwy|parkway|'
          r'ter|terrace|trl|trail|hwy|highway|sq|square|loop|plaza|pike|alley|cv|cove|xing|crossing)')
STATES = frozenset(
    'AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR '
    'PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR'.split()
)
STATE_NAMES = (
    'Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|'
    'Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|'
    'Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|'
    'Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|'
    'West Virginia|Wisconsin|Wyoming|Puerto Rico'
)
_W = r"[A-Za-z][A-Za-z.'\u2019-]*"
_ID = r'(?:\d{1,5}[A-Za-z]?|[A-Za-z]-?\d{1,5}|[A-Za-z])'
ADDRESS_RX = re.compile(
    r'(?:P\.? ?O\.? ?Box #?\d{1,6}'
    rf'|\d{{1,6}}(?:-\d{{1,4}})?[A-Za-z]? (?:(?P<street>(?:{_W}|\d{{1,3}}(?:st|nd|rd|th))(?: (?:{_W}|\d{{1,3}}(?:st|nd|rd|th))){{0,3}}) {STREET}\.?'
    r'(?: (?:[NS]\.?[EW]?\.?|[EW]\.?|North|South|East|West))?'
    r'|(?:[NSEW]\.? )?(?:(?:US|State|County) )?(?:Highway|Hwy|Route|Rte|Road|FM|SR|CR) \d{1,4}[A-Za-z]?)'
    rf'(?:,? (?:Bldg|Building|Floor|Fl)\.? {_ID})?(?:,? (?:(?:Suite|Ste|Unit|Apt|Apartment|Room|Rm|Space|Lot)\.? #?|# ?){_ID})?)'
    rf'(?:(?:(?:,? (?P<city>{_W}(?: {_W}){{0,3}}))?,? (?P<state>{STATE_NAMES}|[A-Za-z]{{2}}))?,? \d{{5}}(?:-\d{{4}})?)?\.?',
    re.I,
)
COMPANY_END = re.compile(r',? (?:l\.?l\.?c|inc|incorporated|corp|corporation|ltd|llp|pllc|co|company|p\.?c)\.?$', re.I)
SHORT_FORMS = frozenset({'st', 'ste', 'mt', 'ft', 'dr', 'mr', 'mrs', 'ms', 'jr', 'sr', 'bros', 'no', 'sq', 'intl', 'natl'})
JOINING = frozenset({'and', '&', '+', 'plus', 'of', 'the', 'for', 'in', 'by', 'a', 'n', 'de', 'la', 'del', 'el', 'y'})
NOT_AT_AN_END = frozenset({'and', '&', '+', 'plus', 'of', 'for', 'in', 'by'})
FAMILY = frozenset({'sons', 'bros', 'brothers', 'sisters', 'daughters'})
NUMBERS = frozenset('one two three four five six seven eight nine ten eleven twelve twenty thirty hundred'.split())

_locks_guard = threading.Lock()
_locks: dict[str, threading.Lock] = {}
_catalog_cache: dict[str, tuple[float, dict]] = {}


class QuestionError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def to_dict(self) -> dict:
        return {'error': self.message, 'code': self.code, **self.extra}


def _lock_for(store) -> threading.Lock:
    key = str(store.path)
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def _iso(dt: datetime | None = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _parse_iso(val) -> datetime | None:
    if not val or not isinstance(val, str):
        return None
    try:
        dt = datetime.fromisoformat(val.strip().replace('Z', '+00:00'))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _norm(v) -> str:
    if v is None:
        return ''
    if isinstance(v, (list, dict)):
        v = json.dumps(v, sort_keys=True)
    return re.sub(r'[^a-z0-9]', '', str(v).lower())


def has_secret(text) -> bool:
    return isinstance(text, str) and any(rx.search(text) for rx in _SECRET_PATTERNS)


def cleaned(text) -> str:
    t = re.sub(r'\s+', ' ', str(text).replace('\u2019', "'").strip().lower())
    return re.sub(r'^([a-z]+), ?(?=[a-z])', r'\1 ', re.sub(r'[.!]+$', '', t))


def is_clear_yes(text) -> bool:
    return cleaned(text) in CLEAR_YES


def is_thanks(text) -> bool:
    return cleaned(text) in THANKS


def _talks(words, among=TALK) -> bool:
    return any({w, re.sub(r"['\u2019]", '', w), *re.split(r"['\u2019-]", w)} & among
               for w in (x.lower().strip('.,') for x in words))


def _new_sentence(words, also=()) -> bool:
    return any(w.endswith('.') and not re.fullmatch(r'(?:[A-Za-z]\.)+', w)
               and w.lower().strip('.') not in {*SHORT_FORMS, *also}
               for w in words[:-1])


def is_address(value: str) -> bool:
    m = ADDRESS_RX.fullmatch(value)
    if not m:
        return False
    st = m.group('state')
    if st and len(st) == 2 and (st.upper() not in STATES or (st.upper() in ('IN', 'OR', 'ME', 'OK', 'HI', 'OH') and not st.isupper())):
        return False
    parts = [(m.group(g) or '').split(' ') for g in ('street', 'city')]
    second = r'(?:st|street|ave?|avenue|rd|road|blvd|boulevard|hwy|highway|suite|ste|unit|apt|box)\.?'
    return not any(_talks(p) or any(re.fullmatch(second, w, re.I) for w in p[1:]) for p in parts)


def is_one_name(value: str) -> bool:
    words = COMPANY_END.sub('', COMPANY_END.sub('', value)).split(' ')
    if len(words) > 8 or not all(re.fullmatch(r'[&+]|[A-Za-z0-9][A-Za-z0-9.\'\u2019-]*(?:&[A-Za-z0-9]+)?', w) for w in words):
        return False
    small = [w.lower().strip('.') for w in words]
    if (_new_sentence(words) or {small[0], small[-1]} & NOT_AT_AN_END
            or any(re.search(r'\d', w) or w in NUMBERS for w in small[1:])
            or any(re.fullmatch(r'l\.?l\.?c|inc|corp|ltd|llp|pllc', w) for w in small)
            or _talks([w for w in words if w.lower() not in JOINING])
            or any(re.search(r'[^su]s$', a) and a not in FAMILY and b not in JOINING for a, b in zip(small[1:], small[2:]))
            or any(re.search(r'[^e]ed$', w) and len(w) > 4 and w not in ('united', 'limited', 'allied', 'certified') for w in small)):
        return False
    return len(words) <= 3 or (not value.isupper() and all(w in JOINING or not x[0].islower() for w, x in zip(small, words)))


# ── pilot gate & off switch ────────────────────────────────────────────────────────────────────
def allowed_tenants() -> frozenset[str]:
    raw = (os.getenv('ONBOARDING_FEED_TENANTS') or '').strip()
    if not raw:
        return DEFAULT_PILOT_TENANTS
    return frozenset(t.strip() for t in raw.split(',') if t.strip())


def off_reason(store) -> str | None:
    """Return a non-empty reason string when the feed is OFF for this store, else None.
    Default is OFF (host 2026-12-30-096); .off always wins over .on; only pilot allowlist tenants can enable."""
    if os.getenv('ONBOARDING_FEED_OFF') == '1':
        return 'env ONBOARDING_FEED_OFF=1'
    db_dir = Path(store.path).parent
    if os.path.lexists(db_dir / 'onboarding-feed.off'):
        return 'tenant onboarding-feed.off is present'
    if store.tenant not in allowed_tenants():
        return f'tenant {store.tenant} is not in pilot allowlist'
    if os.getenv('ONBOARDING_FEED_ENABLED') == '1' or os.path.lexists(db_dir / 'onboarding-feed.on'):
        return None
    return 'onboarding feed is off by default until enabled by operator'


def is_enabled(store) -> bool:
    return off_reason(store) is None


def require_enabled(store) -> None:
    why = off_reason(store)
    if why is not None:
        raise QuestionError(503, 'feed_off', f'Onboarding questions feed is off: {why}')


# ── catalog ────────────────────────────────────────────────────────────────────────────────────
class QuestionCatalog:
    def __init__(self, raw: dict):
        self.raw = raw
        self.version = int(raw.get('version') or 1)
        self.confirm_template = str(raw.get('confirm_ask_template') or CONFIRM_ASK_DEFAULT)
        self.q = {r['id']: dict(r) for r in raw.get('questions', [])}
        self.choice_sets = raw.get('choice_sets') or {}
        lad = raw.get('confidence') or {}
        self.t_answer = float(lad.get('answered_at_or_above', 0.85))
        self.ladder = lad.get('ladder') or {'owner_verbatim_own_channel': 0.95, 'owner_free_text': 0.75}

    def choices(self, qid: str) -> list[dict]:
        c = self.q.get(qid, {}).get('choices') or []
        return self.choice_sets.get(c, []) if isinstance(c, str) else list(c)

    def as_choice(self, qid: str, value) -> dict | None:
        v = str(value or '').strip().lower()
        return next((c for c in self.choices(qid) if v in (c['id'].lower(), c['label'].lower())), None)

    def as_allowed(self, qid: str, value) -> str | None:
        v = re.sub(r'[.!]+$', '', re.sub(r'\s+', ' ', str(value or '').strip().lower()))
        allowed = [str(a).strip().lower() for a in (self.q.get(qid, {}).get('allow_values') or [])]
        return v if v and v in allowed else None

    def stated_value(self, qid: str, words: str) -> str | None:
        al = self.as_allowed(qid, words)
        if al is not None:
            return al
        c = self.as_choice(qid, words)
        if c is not None:
            return c['id']
        vt = self.q.get(qid, {}).get('value_type')
        if not vt:
            return words.strip() or None
        found = {m.group(0) for m in re.finditer(VALUE_RX[vt], words)}
        return found.pop() if len(found) == 1 else None

    def one_value(self, qid: str, value: str) -> bool:
        if not value or not isinstance(value, str):
            return False
        if self.as_allowed(qid, value) is not None or self.as_choice(qid, value) is not None:
            return True
        vt = self.q.get(qid, {}).get('value_type')
        if vt:
            return bool(re.fullmatch(VALUE_RX[vt], value.strip()))
        return not re.search(r'[?\n]|\byour\b.*\bas\b', value, re.I)

    def needs_exact(self, qid: str, value: str) -> bool:
        if self.q.get(qid, {}).get('value_type') or self.as_choice(qid, value) or self.as_allowed(qid, value) is not None:
            return False
        words = value.split(' ')
        shape = self.q.get(qid, {}).get('one_yes')
        plain = (len(words) <= 3 and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.'\u2019-]*", w) for w in words)
                 and not {'and', 'or', 'plus'} & {w.lower().strip(".'-") for w in words})
        if shape == 'name':
            return _talks(words[1:], FOLLOWS) or _new_sentence(words, ('co', 'inc', 'corp', 'ltd')) if plain else not is_one_name(value)
        return not (plain or (shape == 'address' and is_address(value)))

    def readback_text(self, qid: str, value: str, exact: bool = False) -> str | None:
        label = self.q.get(qid, {}).get('label')
        if not label or not self.one_value(qid, value):
            return None
        text = (EXACT if exact else READBACK).format(label=label, value=value)
        return None if has_secret(text) else text

    def pilot_qids(self) -> list[str]:
        rows = [q for q in self.q.values() if q.get('pilot')]
        rows.sort(key=lambda r: (r.get('pilot_rank', 99), r.get('priority', 6), r['id']))
        return [r['id'] for r in rows]

    def followups_for(self, parent_qid: str) -> list[dict]:
        rows = [q for q in self.q.values() if q.get('followup_of') == parent_qid]
        rows.sort(key=lambda r: (r.get('priority', 6), r['id']))
        return rows

    def covered_course_items(self) -> set[str]:
        items = set()
        for q in self.q.values():
            if not (q.get('pilot') or q.get('pilot_followup')):
                continue
            for tgt in q.get('satisfies', []):
                if tgt.startswith('course:'):
                    items.add(tgt.split(':', 1)[1])
            for al in q.get('aliases', []):
                if al.startswith('course:'):
                    items.add(al.split(':', 1)[1])
        return items


def load_catalog(path: Path | None = None) -> QuestionCatalog:
    p = path or CATALOG_PATH
    key = str(p)
    mtime = p.stat().st_mtime
    cached = _catalog_cache.get(key)
    if cached and cached[0] == mtime:
        return QuestionCatalog(cached[1])
    raw = json.loads(p.read_text(encoding='utf-8'))
    _catalog_cache[key] = (mtime, raw)
    return QuestionCatalog(raw)


def covered_course_items(store) -> set[str]:
    """Course curriculum item IDs suppressed while the feed is enabled for this store."""
    if not is_enabled(store):
        return set()
    return load_catalog().covered_course_items()


# ── reading facts & activity from business.db ──────────────────────────────────────────────────
def _all_facts(store) -> list[dict]:
    with store._read() as conn:
        rows = conn.execute(
            "SELECT id, data, created_at FROM records WHERE tenant = ? AND collection = 'owner_fact' "
            "AND archived_at IS NULL ORDER BY rowid ASC",
            (store.tenant,),
        ).fetchall()
    out = []
    for r in rows:
        d = json.loads(r['data'] or '{}')
        d['id'] = r['id']
        d.setdefault('at', d.get('event_at') or r['created_at'])
        out.append(d)
    return out


def _all_events(store) -> list[dict]:
    """Read question_asked, question_readback, question_inbound rows from activity in monotonic id order."""
    with store._read() as conn:
        rows = conn.execute(
            "SELECT id, type, by, at, diff FROM activity WHERE tenant = ? "
            "AND type IN ('question_asked', 'question_readback', 'question_inbound') "
            "ORDER BY id ASC",
            (store.tenant,),
        ).fetchall()
    out = []
    for r in rows:
        diff = json.loads(r['diff'] or '{}') if r['diff'] else {}
        diff['_act_id'] = int(r['id'])
        diff['_type'] = r['type']
        diff['_by'] = r['by']
        diff.setdefault('at', r['at'])
        out.append(diff)
    return out


def _next_seq(facts: list[dict], events: list[dict]) -> int:
    m1 = max((int(f.get('event_seq') or 0) for f in facts), default=0)
    m2 = max((int(e.get('_act_id') or 0) for e in events), default=0)
    return max(m1, m2) + 1


def settle_qid(facts: list[dict], qid: str) -> dict | None:
    """Return the current settled answered `owner_fact` row for `qid`, or None.
    Respects retractions (including cascading built_from), later owner rejections/confirms, and append order."""
    qrows = [f for f in facts if f.get('qid') == qid]
    if not qrows:
        return None
    retracted = {f.get('retracts') for f in qrows if f.get('status') == 'retracted' and f.get('retracts')}
    # Walk backwards to mark any built_from rows of retracted answers as gone too
    gone = set(retracted)
    for f in reversed(qrows):
        if f.get('id') in gone and f.get('built_from'):
            gone.add(f['built_from'])

    live_answers: list[dict] = []
    last_ans_idx = -1
    overtaken = False
    for idx, f in enumerate(qrows):
        st = f.get('status')
        if st == 'retracted' or f.get('id') in gone:
            continue
        if st == 'answered' and f.get('proof') in ('readback', 'tap'):
            live_answers.append(f)
            last_ans_idx = idx
            overtaken = False
        elif st in ('rejected', 'confirm') and f.get('by_owner') and idx > last_ans_idx and last_ans_idx >= 0:
            overtaken = True
    if live_answers and not overtaken:
        return live_answers[-1]
    return None


def _candidate_for(cat: QuestionCatalog, facts: list[dict], qid: str) -> dict | None:
    """Newest owner-stated confirm value not yet answered, rejected, or consumed by an answer."""
    qrows = [f for f in facts if f.get('qid') == qid]
    retracted = {f.get('retracts') for f in qrows if f.get('status') == 'retracted' and f.get('retracts')}
    used = {f.get('built_from') for f in qrows if f.get('built_from') and f.get('id') not in retracted}
    for f in reversed(qrows):
        if f.get('status') == 'answered' and f.get('id') not in retracted:
            return None
        if f.get('status') == 'confirm' and f.get('value') and f.get('by_owner') and f.get('id') not in used:
            if cat.one_value(qid, str(f['value'])):
                return f
    return None


def _render_owner_facts_block(store, cat: QuestionCatalog, facts: list[dict], events: list[dict],
                              booking_enabled: bool | None = None) -> Path:
    """Atomically write `<db_dir>/owner-facts-block.md` (`## OWNER FACTS`) for account-sync."""
    lines = ['## OWNER FACTS', '_Authoritative owner-confirmed answers from business.db (`owner_fact`). Do not re-ask answered items._', '']
    answered_any = False
    for qid in cat.pilot_qids():
        cur = settle_qid(facts, qid)
        if cur:
            answered_any = True
            lines.append(f"- `{qid}`: {cur.get('value')} _(confirmed {cur.get('at')}, proof={cur.get('proof')})_")
        for fu in cat.followups_for(qid):
            fcur = settle_qid(facts, fu['id'])
            if fcur:
                answered_any = True
                lines.append(f"- `{fu['id']}`: {fcur.get('value')} _(confirmed {fcur.get('at')}, proof={fcur.get('proof')})_")
    if not answered_any:
        lines.append('- _(no owner-confirmed facts recorded yet)_')

    nxt = _compute_next(cat, facts, events, n=2, booking_enabled=booking_enabled)
    if nxt:
        lines.append('')
        lines.append('### Next questions (ask at most 1 folded into a reply you are already sending)')
        for item in nxt:
            lines.append(f"- `{item['qid']}` [{item['status']}]: {item['ask']}")

    out_path = Path(store.path).parent / 'owner-facts-block.md'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(out_path.parent), prefix='.owner-facts-block.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + '\n')
        os.chmod(tmp, 0o644)
        os.replace(tmp, out_path)
    except Exception:
        if os.path.exists(tmp):
            try:
                os.rename(tmp, tmp + '.aborted')
            except OSError:
                pass
        raise
    return out_path


def _compute_next(cat: QuestionCatalog, facts: list[dict], events: list[dict], *, n: int = 2,
                  booking_enabled: bool | None = None, now: datetime | None = None) -> list[dict]:
    now_dt = now or datetime.now(timezone.utc)
    ask_counts: dict[str, int] = {}
    for e in events:
        if e.get('_type') == 'question_asked' and e.get('qid'):
            ask_counts[e['qid']] = ask_counts.get(e['qid'], 0) + 1

    # Always include the 10 pilot questions (pilot §2 item 6) plus unlocked follow-ups whose parent is answered
    ordered_qids: list[str] = []
    for pqid in cat.pilot_qids():
        ordered_qids.append(pqid)
        if settle_qid(facts, pqid) is not None:
            for fu in cat.followups_for(pqid):
                ordered_qids.append(fu['id'])

    items: list[dict] = []
    for qid in ordered_qids:
        q = cat.q[qid]
        if booking_enabled is False and q.get('gate') == 'booking':
            continue  # Rule 3: booking.* is not-applicable without a message
        cur = settle_qid(facts, qid)
        status = 'open'
        we_hold = None
        if cur is not None:
            ttl = q.get('ttl_days')
            cdt = _parse_iso(cur.get('at'))
            if ttl and cdt and (now_dt - cdt).days > int(ttl):
                status = 'stale'
                we_hold = cur.get('value')
            else:
                continue  # answered and fresh -> never asked again
        else:
            cand = _candidate_for(cat, facts, qid)
            if cand is not None:
                status = 'confirm'
                we_hold = cand.get('value')
        asked_n = ask_counts.get(qid, 0)
        if status in ('open', 'confirm') and asked_n >= PARK_AFTER_ASKS:
            continue  # parked after 3 unanswered asks
        # Host Rule 4: if we already hold a value, ask "We have X. Is that right?" instead of open question
        ask_text = cat.confirm_template.format(value=we_hold) if we_hold else q['ask']
        bonus = {'stale': -1.0, 'confirm': -0.5, 'open': 0.0}[status]
        score = float(q.get('priority', 6)) + bonus - (1.0 if q.get('gate') else 0.0)
        items.append({
            'qid': qid,
            'field': q.get('field', qid),
            'status': status,
            'ask': ask_text,
            'why': q.get('why', ''),
            'we_hold': we_hold,
            'asked_before': asked_n,
            'choices': cat.choices(qid),
            'allow_values': q.get('allow_values') or [],
            'current_fact_id': cur['id'] if cur else 'none',
            '_score': score,
            '_rank': q.get('pilot_rank', 50),
        })
    items.sort(key=lambda r: (r['_score'], r['_rank'], r['qid']))
    out = []
    for it in items[:max(0, int(n))]:
        it.pop('_score', None)
        it.pop('_rank', None)
        out.append(it)
    return out


# ── public service API ─────────────────────────────────────────────────────────────────────────
def next_questions(store, *, n: int = 2, channel: str = 'sms', booking_enabled: bool | None = None,
                   now: datetime | None = None) -> dict:
    require_enabled(store)
    cat = load_catalog()
    facts = _all_facts(store)
    events = _all_events(store)
    return {
        'tenant': store.tenant,
        'channel': channel,
        'text_only_pilot': True,
        'questions': _compute_next(cat, facts, events, n=n, booking_enabled=booking_enabled, now=now),
    }


def list_facts(store, *, booking_enabled: bool | None = None) -> dict:
    require_enabled(store)
    cat = load_catalog()
    facts = _all_facts(store)
    events = _all_events(store)
    ask_counts: dict[str, int] = {}
    for e in events:
        if e.get('_type') == 'question_asked' and e.get('qid'):
            ask_counts[e['qid']] = ask_counts.get(e['qid'], 0) + 1

    settled = {}
    statuses = {}
    for qid in cat.pilot_qids():
        q = cat.q[qid]
        if booking_enabled is False and q.get('gate') == 'booking':
            statuses[qid] = 'not-applicable'
            continue
        cur = settle_qid(facts, qid)
        if cur:
            settled[qid] = cur
            statuses[qid] = 'answered'
        elif ask_counts.get(qid, 0) >= PARK_AFTER_ASKS:
            statuses[qid] = 'parked'
        elif _candidate_for(cat, facts, qid):
            statuses[qid] = 'confirm'
        else:
            statuses[qid] = 'open'
        for fu in cat.followups_for(qid):
            fqid = fu['id']
            if booking_enabled is False and fu.get('gate') == 'booking':
                statuses[fqid] = 'not-applicable'
                continue
            fcur = settle_qid(facts, fqid)
            if fcur:
                settled[fqid] = fcur
                statuses[fqid] = 'answered'
    return {
        'tenant': store.tenant,
        'catalog_version': cat.version,
        'settled': settled,
        'statuses': statuses,
        'total_rows': len(facts),
    }


def _check_verified_owner_phone(phone: str, *, event_at: datetime | None = None, now: datetime | None = None) -> tuple[str, str]:
    status, reason, _vdt = _vo.verify_phone_proof(phone, event_at=event_at, now=now)
    if status == 'proof_expired':
        raise QuestionError(409, 'proof_expired', reason)
    if status == 'predates_verification':
        raise QuestionError(409, 'predates_verification', reason)
    return status, reason


def ask_question(store, qid: str, body: dict | None, *, by: str, now: datetime | None = None) -> dict:
    require_enabled(store)
    cat = load_catalog()
    if qid not in cat.q:
        raise QuestionError(404, 'unknown_question', f'Unknown catalog question: {qid}')
    body = body or {}
    channel = str(body.get('channel') or 'sms').strip().lower()
    if channel != 'sms':
        raise QuestionError(403, 'text_only_pilot', 'Pilot is text-only (channel must be sms)')
    to = str(body.get('to') or '').strip()
    status, reason = _check_verified_owner_phone(to, now=now)
    if status != 'yes':
        raise QuestionError(403, 'owner_not_verified', f'Recipient is not a verified owner phone: {reason}')
    norm_to = _vo.normalise_phone(to)
    with _lock_for(store):
        facts = _all_facts(store)
        cand = _candidate_for(cat, facts, qid)
        text = cat.confirm_template.format(value=cand['value']) if cand else cat.q[qid]['ask']
        msg_id = str(body.get('message_id') or f'ask-{uuid.uuid4().hex[:12]}')
        at = _iso(now)
        store.note_activity(
            collection='owner_fact',
            record_id=None,
            type_='question_asked',
            by=by,
            diff={'message_id': msg_id, 'qid': qid, 'channel': channel, 'to': norm_to, 'text': text, 'at': at},
        )
    return {'message_id': msg_id, 'qid': qid, 'channel': channel, 'to': norm_to, 'text': text, 'at': at}


def send_readback(store, qid: str, body: dict | None, *, by: str, now: datetime | None = None) -> dict:
    require_enabled(store)
    cat = load_catalog()
    if qid not in cat.q:
        raise QuestionError(404, 'unknown_question', f'Unknown catalog question: {qid}')
    body = body or {}
    channel = str(body.get('channel') or 'sms').strip().lower()
    if channel != 'sms':
        raise QuestionError(403, 'text_only_pilot', 'Pilot is text-only (channel must be sms)')
    to = str(body.get('to') or '').strip()
    status, reason = _check_verified_owner_phone(to, now=now)
    if status != 'yes':
        raise QuestionError(403, 'owner_not_verified', f'Recipient is not a verified owner phone: {reason}')
    norm_to = _vo.normalise_phone(to)

    choice = body.get('choice')
    with _lock_for(store):
        facts = _all_facts(store)
        if choice is not None:
            c = cat.as_choice(qid, choice)
            if c is None:
                raise QuestionError(422, 'invalid_choice', f'Choice {choice!r} is not in catalog for {qid}')
            value, cand_id = c['id'], None
        else:
            cand = _candidate_for(cat, facts, qid)
            if cand is None:
                raise QuestionError(422, 'no_candidate', f'No stored owner value to read back for {qid}')
            value, cand_id = str(cand['value']), cand['id']
        exact = bool(
            (choice is None and cand.get('agreed'))
            or (cand_id and any(f.get('built_from') == cand_id and f.get('agreed') for f in facts))
        )
        text = cat.readback_text(qid, value, exact=exact)
        if not text:
            raise QuestionError(422, 'cannot_readback', 'Value cannot be read back safely as a single fact')
        msg_id = str(body.get('message_id') or f'rb-{uuid.uuid4().hex[:12]}')
        at = _iso(now)
        store.note_activity(
            collection='owner_fact',
            record_id=cand_id,
            type_='question_readback',
            by=by,
            diff={
                'message_id': msg_id,
                'qid': qid,
                'channel': channel,
                'to': norm_to,
                'value': value,
                'candidate_id': cand_id,
                'exact': exact,
                'text': text,
                'at': at,
            },
        )
    return {'message_id': msg_id, 'qid': qid, 'channel': channel, 'to': norm_to, 'value': value,
            'exact': exact, 'text': text, 'at': at}


def record_inbound(store, body: dict | None, *, by: str, now: datetime | None = None) -> dict:
    """Store an inbound owner/sender message in activity. Refuses secrets (422) BEFORE storage."""
    require_enabled(store)
    if not isinstance(body, dict):
        raise QuestionError(400, 'bad_json', 'Body must be a JSON object')
    text = body.get('text')
    if not isinstance(text, str) or not text.strip():
        raise QuestionError(422, 'words_required', 'Inbound message text is required')
    if has_secret(text):
        raise QuestionError(422, 'secret_refused', 'Message contains a key, password, or bank detail and was refused before storage')
    channel = str(body.get('channel') or 'sms').strip().lower()
    if channel != 'sms':
        raise QuestionError(403, 'text_only_pilot', 'Pilot is text-only (channel must be sms)')
    sender_raw = str(body.get('sender') or '').strip()
    norm_sender = _vo.normalise_phone(sender_raw) if sender_raw.startswith('+') else ''
    at_raw = body.get('at')
    at_dt = _parse_iso(at_raw) if at_raw else (now or datetime.now(timezone.utc))
    if at_dt is None:
        raise QuestionError(422, 'bad_timestamp', 'at must be an ISO-8601 UTC timestamp')
    at = _iso(at_dt)
    msg_id = str(body.get('message_id') or f'in-{uuid.uuid4().hex[:12]}')
    with _lock_for(store):
        existing = _all_events(store)
        if any(e.get('message_id') == msg_id for e in existing):
            raise QuestionError(409, 'duplicate_message_id', f'message_id {msg_id!r} already recorded')
        store.note_activity(
            collection='owner_fact',
            record_id=None,
            type_='question_inbound',
            by=by,
            diff={
                'message_id': msg_id,
                'channel': channel,
                'sender': sender_raw,
                'norm_sender': norm_sender,
                'text': text.strip(),
                'at': at,
            },
        )
    return {'message_id': msg_id, 'channel': channel, 'sender': norm_sender or sender_raw, 'at': at}


def answer_from_message(store, body: dict | None, *, if_match: str | None, by: str, agent: bool = True,
                        now: datetime | None = None) -> dict:
    """THE one server answer function (design §2 & §4). Caller names only a stored `message_id` + `If-Match`."""
    require_enabled(store)
    if not isinstance(body, dict) or not isinstance(body.get('message_id'), str) or not body['message_id'].strip():
        raise QuestionError(422, 'message_id_required', 'Send {"message_id": "<stored inbound message id>"}')
    msg_id = body['message_id'].strip()
    cat = load_catalog()
    booking_enabled = body.get('booking_enabled')

    with _lock_for(store):
        facts = _all_facts(store)
        events = _all_events(store)
        idx = next((i for i, e in enumerate(events)
                    if e.get('_type') == 'question_inbound' and e.get('message_id') == msg_id), None)
        if idx is None:
            raise QuestionError(404, 'message_not_found', f'No stored inbound message {msg_id!r}')
        msg = events[idx]
        text = str(msg.get('text') or '').strip()
        if not text:
            raise QuestionError(422, 'words_required', 'Inbound message has no words')
        if has_secret(text):
            raise QuestionError(422, 'secret_refused', 'Refused: password, key, or bank detail')

        sender_raw = str(msg.get('sender') or '')
        norm_sender = str(msg.get('norm_sender') or '')
        msg_dt = _parse_iso(msg.get('at'))
        if msg_dt is None:
            raise QuestionError(422, 'unreadable_time', 'Stored message timestamp cannot be parsed')

        # Find prior outbound ask or read-back to this person on the same channel
        prior_out = [e for e in events[:idx]
                     if e.get('_type') in ('question_asked', 'question_readback')
                     and e.get('channel') == msg.get('channel')
                     and e.get('to') == norm_sender]
        if not prior_out:
            raise QuestionError(404, 'no_prior_question', 'No stored question to this person before that message')
        last_out = prior_out[-1]
        qid = last_out['qid']

        # If-Match concurrency check
        cur = settle_qid(facts, qid)
        expected_match = cur['id'] if cur else 'none'
        if not if_match or if_match.strip() != expected_match:
            raise QuestionError(409, 'if_match_conflict',
                                f'If-Match must be {expected_match!r} (got {if_match!r})',
                                expected=expected_match)

        # Replay / ordering guard: message or a newer inbound message already filed for this qid
        msg_seq = int(msg['_act_id'])
        if any(f.get('qid') == qid and int(f.get('event_seq') or 0) >= msg_seq for f in facts):
            raise QuestionError(409, 'message_already_used', 'This message or a newer one was already filed for this question')

        # Thanks directly after a yes -> 200 idle, store nothing (host ruling 2026-12-22-037)
        if is_thanks(text) and cur is not None and cur.get('proof') == 'readback':
            # Check no new outbound question or other inbound message intervened since the yes
            cur_seq = int(cur.get('event_seq') or 0)
            between = [e for e in events if cur_seq < int(e['_act_id']) < msg_seq]
            if not between and cur.get('channel') == msg.get('channel'):
                return {'status': 'idle', 'reason': 'only a thanks after the yes: nothing to store', 'fact': None}

        # Verify owner phone proof (checks 365-day expiry AND verified_at pre-date!)
        proof_status, proof_reason, _vdt = _vo.verify_phone_proof(sender_raw, event_at=msg_dt, now=now)
        if proof_status == 'proof_expired':
            raise QuestionError(409, 'proof_expired', proof_reason)
        if proof_status == 'predates_verification':
            raise QuestionError(409, 'predates_verification', proof_reason)
        is_owner = (proof_status == 'yes')

        # Check whether this is a clear yes directly answering the immediately preceding read-back within 6h
        intervening = [e for e in events[events.index(last_out) + 1:idx]
                       if e.get('channel') == msg.get('channel')
                       and (e.get('to') == norm_sender or e.get('norm_sender') == norm_sender)]
        rb_dt = _parse_iso(last_out.get('at'))
        within_window = (rb_dt is not None and 0 <= (msg_dt - rb_dt).total_seconds() <= READBACK_WINDOW_S)
        direct_yes = (
            is_owner
            and last_out.get('_type') == 'question_readback'
            and not intervening
            and within_window
            and is_clear_yes(text)
        )

        # Also verify no newer owner message arrived after this message on this thread before accepting an old yes
        if direct_yes:
            later_in = [e for e in events[idx + 1:]
                        if e.get('_type') == 'question_inbound' and e.get('norm_sender') == norm_sender]
            if later_in:
                raise QuestionError(409, 'overtaken_by_later_message',
                                    'A later owner message arrived after this yes: read the value back again')

        src = {
            'channel': msg.get('channel', 'sms'),
            'ref': msg_id,
            'confidence': cat.ladder.get('owner_verbatim_own_channel', 0.95) if direct_yes else cat.ladder.get('owner_free_text', 0.75),
            'words': text[:500],
        }

        if direct_yes:
            rb_val = str(last_out['value'])
            needs_second = cat.needs_exact(qid, rb_val) and not bool(last_out.get('exact'))
            if needs_second:
                row_data = {
                    'qid': qid,
                    'field': cat.q[qid].get('field', qid),
                    'value': rb_val,
                    'value_norm': _norm(rb_val),
                    'status': 'confirm',
                    'proof': '',
                    'confidence': float(cat.ladder.get('owner_free_text', 0.75)),
                    'words': text,
                    'channel': msg.get('channel', 'sms'),
                    'ref': msg_id,
                    'by_owner': True,
                    'built_from': last_out.get('candidate_id') or '',
                    'readback_ref': last_out.get('message_id') or '',
                    'agreed': True,
                    'event_seq': msg_seq,
                    'event_at': msg.get('at'),
                    'catalog_version': cat.version,
                }
            else:
                row_data = {
                    'qid': qid,
                    'field': cat.q[qid].get('field', qid),
                    'value': rb_val,
                    'value_norm': _norm(rb_val),
                    'status': 'answered',
                    'proof': 'readback',
                    'confidence': float(cat.ladder.get('owner_verbatim_own_channel', 0.95)),
                    'words': text,
                    'channel': msg.get('channel', 'sms'),
                    'ref': msg_id,
                    'by_owner': True,
                    'supersedes': cur['id'] if cur else '',
                    'built_from': last_out.get('candidate_id') or '',
                    'readback_ref': last_out.get('message_id') or '',
                    'agreed': False,
                    'event_seq': msg_seq,
                    'event_at': msg.get('at'),
                    'catalog_version': cat.version,
                }
        else:
            val = cat.stated_value(qid, text)
            row_data = {
                'qid': qid,
                'field': cat.q[qid].get('field', qid),
                'value': val or '',
                'value_norm': _norm(val) if val else '',
                'status': 'confirm',
                'proof': '',
                'confidence': float(cat.ladder.get('owner_free_text', 0.75)) if is_owner else 0.5,
                'words': text,
                'channel': msg.get('channel', 'sms'),
                'ref': msg_id,
                'by_owner': is_owner,
                'agreed': False,
                'event_seq': msg_seq,
                'event_at': msg.get('at'),
                'catalog_version': cat.version,
            }

        rec = store.create('owner_fact', row_data, by=by, source=src, agent=agent, route=True)
        facts_after = _all_facts(store)
        block_path = _render_owner_facts_block(store, cat, facts_after, events, booking_enabled=booking_enabled)

    mem_line = (
        f"Owner confirmed {qid} = {row_data['value']} (via readback {msg_id})"
        if row_data['status'] == 'answered'
        else f"Owner replied for {qid}: {row_data['value'] or text[:80]} (needs read-back confirmation)"
    )
    return {
        'status': 'stored',
        'fact': {'id': rec['id'], **rec['data']},
        'memory_line': mem_line,
        'owner_facts_block': str(block_path),
    }


def tap_answer(*_args, **_kwargs):
    """JamDash tap-to-answer is disabled in the text-only pilot (host mail 002 & 096)."""
    raise QuestionError(403, 'text_only_pilot',
                        'JamDash tap-to-answer is disabled in the text-only pilot until tap proof exists')


def retract_fact(store, qid: str, body: dict | None, *, if_match: str | None, by: str, agent: bool = False,
                 now: datetime | None = None) -> dict:
    """Undo the current answered fact for `qid` by appending a `retracted` row.
    DESIGN §7: Undo STILL WORKS while the feed is off."""
    cat = load_catalog()
    if qid not in cat.q:
        raise QuestionError(404, 'unknown_question', f'Unknown catalog question: {qid}')
    reason = str((body or {}).get('reason') or 'retracted').strip()[:300]

    with _lock_for(store):
        facts = _all_facts(store)
        events = _all_events(store)
        cur = settle_qid(facts, qid)
        if cur is None or not if_match or if_match.strip() != cur['id']:
            raise QuestionError(409, 'if_match_conflict',
                                f'If-Match must match current answer {cur["id"] if cur else "none"!r}')
        seq = _next_seq(facts, events)
        at = _iso(now)
        row_data = {
            'qid': qid,
            'field': cat.q[qid].get('field', qid),
            'value': '',
            'value_norm': '',
            'status': 'retracted',
            'proof': '',
            'confidence': 0.0,
            'words': reason,
            'channel': 'retract',
            'ref': cur['id'],
            'by_owner': not agent,
            'retracts': cur['id'],
            'event_seq': seq,
            'event_at': at,
            'catalog_version': cat.version,
        }
        src = {'channel': 'web', 'ref': cur['id'], 'confidence': 1.0, 'words': reason}
        rec = store.create('owner_fact', row_data, by=by, source=src, agent=agent, route=True)
        facts_after = _all_facts(store)
        prev = settle_qid(facts_after, qid)
        _render_owner_facts_block(store, cat, facts_after, events)

    return {
        'row': {'id': rec['id'], **rec['data']},
        'restore': prev['value'] if prev else None,
        'current_fact_id': prev['id'] if prev else 'none',
    }

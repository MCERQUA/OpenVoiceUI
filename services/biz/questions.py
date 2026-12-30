"""services/biz/questions.py — Onboarding Questions Feed server logic (pledge b8e86763, host 2026-12-30-096/098/099).

Design: docs/jambot/onboarding-questions-feed-design.md
Pilot:  docs/jambot/onboarding-questions-feed-pilot-20261224.md (test-dev only, text-only, default-OFF)

Invariants enforced here (never delegated to callers):
  1. Default-OFF + kill switch + pilot allowlist:
     - OFF by default (503 `feed_off`) unless explicitly enabled (`ONBOARDING_FEED_ENABLED=1` or
       `<db_dir>/onboarding-feed.on`) AND NOT turned off (`ONBOARDING_FEED_OFF=1` or `<db_dir>/onboarding-feed.off`)
       AND `store.tenant` is in the pilot allowlist (default: `test-dev`).
     - `.off` always wins over `.on`.
     - Undo / retract (`retract_fact`) STILL works while the feed is off (design §7), without writing next prompts.
  2. Text-only pilot (host mail 002 & 096):
     - JamDash tap-to-answer is structurally refused (`403 text_only_pilot`) until tap proof exists.
  3. Unforgeable router-written transport proof (host 098/099 + sms-host 100):
     - There is NO agent-writable inbound endpoint. Both outbound read-backs and inbound owner texts are read from
       the router-written read-only per-tenant transport record (`services/biz/sms_transport.py`).
     - Admin-line traffic (`inkbox:admin`), local fallback IDs, masked/altered owner texts (`masked: true`), and
       read-backs that later failed at the carrier (`dir: delivery_failed` from the */10 delivery reconciler) are
       refused. Note: carrier failures arrive on the reconciler's */10 cadence (and feed-watch.py audits them too).
  4. Verified owner proof (host mail 002 + pilot §2 item 4):
     - Reads the operator's read-only verified-owner record per call through `services/biz/verified_owner.verify_phone_proof()`.
     - Proof older than 365 days returns `409 proof_expired` ("ask for owner proof again", never a silent no).
     - Inbound yes timestamped before `verified_at` returns `409 predates_verification`.
  5. Multi-process DB atomicity:
     - Reads, order checks, and `owner_fact` inserts execute in one SQLite `BEGIN IMMEDIATE` transaction (`store._tx()`)
       with DB unique index `idx_owner_fact_unique_ref`, chronological `settle_qid`, and `flock`-ordered block renders.
  6. Plain single-line owner data & secret refusal (`422 secret_refused`):
     - Owner values are flattened to one plain line (`_one_line_plain`) and `\r`/`\n`/Unicode separators are rejected.
  7. 6-hour read-back window:
     - Counted strictly from the read-back sent timestamp (`rb.at`) to the owner's reply timestamp (`msg.at`), NOT
       when an agent later calls `/questions/answer`.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from services.biz import sms_transport as _transport
from services.biz import verified_owner as _vo

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / 'default-schemas/questions/catalog.json'
DEFAULT_PILOT_TENANTS = frozenset({'test-dev'})
DEFAULT_IN_APP_TENANTS = frozenset({'test-dev'})
TEXT_NOT_USED_STATUS = 'text is not used here'
# 6-hour read-back window: strictly measured from read-back sent timestamp to the owner's reply timestamp
# (not when an agent later files the answer).
READBACK_WINDOW_S = 6 * 3600
PARK_AFTER_ASKS = 3

# In-app tap answers prove whose Clerk sign-in sent the request, not a separate out-of-band confirmation.
# They are structurally refused for money, logins/access, legal names, and anything that sends a message.
_TAP_FORBIDDEN_QIDS = frozenset({
    'company.legal_name',
    'alerts.lead_notify_targets',
    'alerts.lead_notify_email',
    'company.public_email',
    'booking.calendar_link',
    'offer.financing',
    'pricing.ranges',
    'reviews.ask_workflow',
    'analytics.access',
    'contact.owner_identity',
})
_TAP_FORBIDDEN_PREFIXES = (
    'alerts.',
    'comms.',
    'pricing.',
    'payment.',
    'billing.',
    'money.',
    'domain.',
    'email.',
    'analytics.',
    'login.',
    'auth.',
    'credentials.',
)
_TAP_FORBIDDEN_TOKENS = (
    'legal_name',
    'price',
    'pricing',
    'financing',
    'payment',
    'billing',
    'deposit',
    'cost',
    'login',
    'password',
    'access',
    'credential',
    'auth',
    'calendar_link',
)
_TAP_FORBIDDEN_SATISFIES_PREFIXES = (
    'comms:',
    'booking:webhook_',
    'booking:confirmation_',
    'booking:organizer_email',
)

READBACK = 'I have your {label} as {value}, right?'
READBACK_RX = re.compile(r'I have your (.+?) as (.+), right\?')
EXACT = 'Word for word, is "{value}" your whole {label} and nothing else?'
EXACT_RX = re.compile(r'Word for word, is "(.+)" your whole (.+?) and nothing else\?')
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

_LINE_BREAK_RE = re.compile(r'[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+')
_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]+')

_catalog_cache: dict[str, tuple[float, dict]] = {}
_LAST_PUBLISH_FAIL_VER: dict[str, int] = {}


class QuestionError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def to_dict(self) -> dict:
        return {'error': self.message, 'code': self.code, **self.extra}


def _one_line_plain(v) -> str:
    """Flatten any line breaks (\\r, \\n, Unicode separators) and control chars so owner data can never inject headings."""
    s = _LINE_BREAK_RE.sub(' ', str(v or ''))
    s = _CTRL_RE.sub(' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def _ensure_unique_ref_index(conn) -> None:
    """DB-enforced guard: one inbound message ref may be filed at most once per (tenant, qid) across all processes."""
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_owner_fact_unique_ref "
        "ON records(tenant, json_extract(data, '$.qid'), json_extract(data, '$.ref')) "
        "WHERE collection = 'owner_fact' AND archived_at IS NULL "
        "AND json_extract(data, '$.status') != 'retracted' "
        "AND COALESCE(json_extract(data, '$.ref'), '') != ''"
    )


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


def in_app_tenants() -> frozenset[str]:
    raw = os.getenv('ONBOARDING_FEED_IN_APP_TENANTS')
    if raw is None:
        return DEFAULT_IN_APP_TENANTS
    return frozenset(t.strip() for t in raw.split(',') if t.strip())


def _is_in_app_tenant(tenant: str | None) -> bool:
    return bool(tenant and tenant in in_app_tenants())


def _text_mode_fields(tenant: str | None) -> dict:
    if _is_in_app_tenant(tenant):
        return {
            'text_only_pilot': False,
            'in_app_only': True,
            'text_status': TEXT_NOT_USED_STATUS,
        }
    return {
        'text_only_pilot': True,
        'in_app_only': False,
        'text_status': 'text',
    }


def _tap_refusal_reason(cat: QuestionCatalog, qid: str) -> str | None:
    """Return a plain refusal reason when `qid` must never be answered by an in-app tap
    (money, logins/access, legal names, or anything that sends a message)."""
    q = cat.q.get(qid)
    if q is None:
        return 'unknown question'
    ql = qid.lower()
    if ql in _TAP_FORBIDDEN_QIDS or any(ql.startswith(p) for p in _TAP_FORBIDDEN_PREFIXES):
        return f'{qid} cannot be answered by in-app tap (restricted: money, logins, legal names, or outbound messaging)'
    if q.get('kind') == 'task':
        return f'{qid} is an owner account/access task and cannot be answered by in-app tap'
    if any(tok in ql for tok in _TAP_FORBIDDEN_TOKENS):
        return f'{qid} cannot be answered by in-app tap (restricted category)'
    for sat in (q.get('satisfies') or ()):
        sl = str(sat).lower()
        if 'legalname' in sl or any(sl.startswith(p) for p in _TAP_FORBIDDEN_SATISFIES_PREFIXES):
            return f'{qid} affects outbound messaging or legal identity and cannot be answered by in-app tap'
    return None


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


@contextlib.contextmanager
def _feed_write_tx(store, *, raise_if_off: bool = True):
    """Acquire the SQLite write lock (`store._tx()`) and re-check the off-switch INSIDE the lock
    before any feed write proceeds (`retract_fact` is the sole intentional exception)."""
    with store._tx() as conn:
        if off_reason(store) is not None:
            if raise_if_off:
                require_enabled(store)
            yield None
            return
        yield conn


# ── catalog ────────────────────────────────────────────────────────────────────────────────────
class QuestionCatalog:
    def __init__(self, raw: dict):
        self.raw = raw
        self.version = int(raw.get('version') or 1)
        self.confirm_template = str(raw.get('confirm_ask_template') or CONFIRM_ASK_DEFAULT)
        self.q = {r['id']: dict(r) for r in raw.get('questions', [])}
        self.by_label = {r['label'].lower(): r['id'] for r in raw.get('questions', []) if r.get('label')}
        self.by_ask = {
            r[k].strip(): r['id']
            for r in raw.get('questions', [])
            for k in ('ask', 'choice_ask')
            if r.get(k)
        }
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
        return not re.search(r'[?\r\n\v\f\x1c-\x1e\x85\u2028\u2029]|\byour\b.*\bas\b', value, re.I)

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

    def parse_said_readback(self, text: str) -> tuple[str, str, bool] | None:
        """Parse an outbound server read-back sentence into (qid, value, is_exact), or None."""
        t = str(text or '').strip()
        m = READBACK_RX.fullmatch(t)
        if m:
            qid = self.by_label.get(m.group(1).lower())
            return (qid, m.group(2), False) if qid else None
        x = EXACT_RX.fullmatch(t)
        if x:
            qid = self.by_label.get(x.group(2).lower())
            return (qid, x.group(1), True) if qid else None
        return None

    def is_checkable_value(self, qid: str, value: str) -> bool:
        """True when the catalog can validate `value` itself (choice, allowed sentinel, or phone/email)."""
        if self.as_choice(qid, value) is not None or self.as_allowed(qid, value) is not None:
            return True
        vt = self.q.get(qid, {}).get('value_type')
        return bool(vt and re.fullmatch(VALUE_RX[vt], str(value).strip()))

    def asked_qid_from_text(self, text: str) -> str | None:
        """Match an outbound question sentence from the transport log to a single catalog qid."""
        t = str(text or '').strip()
        if t in self.by_ask:
            return self.by_ask[t]
        rb = self.parse_said_readback(t)
        if rb:
            return rb[0]
        return None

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
def _all_facts(store, conn=None, *, reconcile: bool = True) -> list[dict]:
    if conn is None and reconcile:
        _reconcile_late_failures(store)
        _sync_owner_facts_block(store)
    sql = (
        "SELECT id, data, created_at FROM records WHERE tenant = ? AND collection = 'owner_fact' "
        "AND archived_at IS NULL ORDER BY rowid ASC"
    )
    if conn is not None:
        rows = conn.execute(sql, (store.tenant,)).fetchall()
    else:
        with store._read() as c:
            rows = c.execute(sql, (store.tenant,)).fetchall()
    out = []
    for r in rows:
        d = json.loads(r['data'] or '{}')
        d['id'] = r['id']
        d.setdefault('at', d.get('event_at') or r['created_at'])
        out.append(d)
    return out


def _all_events(store, conn=None) -> list[dict]:
    """Read question_asked and question_readback rows from activity in monotonic id order."""
    sql = (
        "SELECT id, type, by, at, diff FROM activity WHERE tenant = ? "
        "AND type IN ('question_asked', 'question_readback') "
        "ORDER BY id ASC"
    )
    if conn is not None:
        rows = conn.execute(sql, (store.tenant,)).fetchall()
    else:
        with store._read() as c:
            rows = c.execute(sql, (store.tenant,)).fetchall()
    out = []
    for r in rows:
        diff = json.loads(r['diff'] or '{}') if r['diff'] else {}
        diff['_act_id'] = int(r['id'])
        diff['_type'] = r['type']
        diff['_by'] = r['by']
        diff.setdefault('at', r['at'])
        out.append(diff)
    return out


def _transport_seq(msg: dict, idx: int) -> int:
    """Deterministic monotonic sequence number (epoch ms + tie-breaker) from transport message timestamp."""
    return int(msg['_dt'].timestamp() * 1000) * 1000 + (idx % 1000)


def _next_retract_seq(facts: list[dict], now_dt: datetime) -> int:
    m1 = max((int(f.get('event_seq') or 0) for f in facts), default=0)
    now_seq = int(now_dt.timestamp() * 1000) * 1000
    return max(m1 + 2, now_seq)


def _ensure_block_state_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS owner_facts_block_state ("
        "tenant TEXT PRIMARY KEY, "
        "db_version INTEGER NOT NULL DEFAULT 0, "
        "published_version INTEGER NOT NULL DEFAULT 0)"
    )


def _bump_block_version(conn, tenant: str) -> int:
    """Record in the SAME DB transaction as a fact change that `owner-facts-block.md` needs publishing."""
    _ensure_block_state_table(conn)
    conn.execute(
        "INSERT INTO owner_facts_block_state (tenant, db_version, published_version) "
        "VALUES (?, 1, 0) "
        "ON CONFLICT(tenant) DO UPDATE SET db_version = db_version + 1",
        (tenant,),
    )
    row = conn.execute(
        "SELECT db_version FROM owner_facts_block_state WHERE tenant = ?",
        (tenant,),
    ).fetchone()
    return int(row[0])


def _read_block_versions(store, conn=None) -> tuple[int, int]:
    """Return `(db_version, published_version)` for this tenant, or `(0, 0)` if table/row absent."""
    sql = "SELECT db_version, published_version FROM owner_facts_block_state WHERE tenant = ?"
    try:
        if conn is not None:
            row = conn.execute(sql, (store.tenant,)).fetchone()
        else:
            with store._read() as c:
                row = c.execute(sql, (store.tenant,)).fetchone()
    except sqlite3.OperationalError:
        return 0, 0
    if not row:
        return 0, 0
    return int(row[0] or 0), int(row[1] or 0)


def _mark_block_published(store, version: int) -> None:
    with store._tx() as conn:
        _ensure_block_state_table(conn)
        conn.execute(
            "INSERT INTO owner_facts_block_state (tenant, db_version, published_version) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT(tenant) DO UPDATE SET "
            "db_version = MAX(db_version, excluded.db_version), "
            "published_version = MAX(published_version, excluded.published_version)",
            (store.tenant, version, version),
        )


def _same_thread(m: dict, owner: str, biz_line: str) -> bool:
    """True iff transport row `m` belongs to the exact (owner <-> biz_line) pair."""
    return (
        (m['dir'] == 'in' and m['from'] == owner and m['to'] == biz_line)
        or (m['dir'] == 'out' and m['from'] == biz_line and m['to'] == owner)
    )


def _retracted_lineage(qrows: list[dict]) -> set[str]:
    """Return all row IDs withdrawn by an undo, closed over every candidate/answer/needs-read-back
    it was built from or that was built from / invalidated it."""
    gone = {f.get('retracts') for f in qrows if f.get('status') == 'retracted' and f.get('retracts')}
    if not gone:
        return gone
    changed = True
    while changed:
        changed = False
        for f in qrows:
            fid = f.get('id')
            bf = f.get('built_from')
            inv = f.get('invalidates')
            if fid in gone:
                if bf and bf not in gone:
                    gone.add(bf)
                    changed = True
                if inv and inv not in gone:
                    gone.add(inv)
                    changed = True
            else:
                if (bf and bf in gone) or (inv and inv in gone):
                    if fid:
                        gone.add(fid)
                        changed = True
    return gone


def settle_qid(facts: list[dict], qid: str) -> dict | None:
    """Return the current settled `owner_fact` row for `qid` (`answered` or `needs-read-back`), or None.
    Respects retractions (withdrawing the full built_from / invalidates lineage and clearing needs-read-back),
    late carrier failures (`needs-read-back`), later owner rejections/confirms, and chronological event_seq."""
    raw_qrows = [f for f in facts if f.get('qid') == qid]
    if not raw_qrows:
        return None
    qrows = [f for _, f in sorted(enumerate(raw_qrows), key=lambda p: (int(p[1].get('event_seq') or 0), p[0]))]
    gone = _retracted_lineage(qrows)
    invalidated = {
        f.get('invalidates')
        for f in qrows
        if f.get('status') == 'needs-read-back' and f.get('invalidates') and f.get('id') not in gone
    }
    inv_built_from = {
        f.get('built_from')
        for f in qrows
        if f.get('id') in invalidated and f.get('built_from')
    }
    inv_lineage = invalidated | inv_built_from | {
        f.get('id')
        for f in qrows
        if f.get('built_from') and f.get('built_from') in inv_built_from and f.get('status') == 'confirm'
    }

    live_answers: list[dict] = []
    last_ans_idx = -1
    overtaken_by_owner = False
    needs_rb_row: dict | None = None
    for idx, f in enumerate(qrows):
        st = f.get('status')
        if st == 'retracted':
            needs_rb_row = None
            continue
        fid = f.get('id')
        if fid in gone or fid in inv_lineage:
            continue
        if st == 'answered' and f.get('proof') in ('readback', 'tap'):
            live_answers.append(f)
            last_ans_idx = idx
            overtaken_by_owner = False
            needs_rb_row = None
        elif st == 'needs-read-back':
            needs_rb_row = f
        elif st in ('rejected', 'confirm') and f.get('by_owner') and idx > last_ans_idx and (last_ans_idx >= 0 or needs_rb_row is not None):
            overtaken_by_owner = True
            needs_rb_row = None
    if needs_rb_row is not None:
        return needs_rb_row
    if live_answers and not overtaken_by_owner:
        return live_answers[-1]
    return None


def _settled_answer(facts: list[dict], qid: str) -> dict | None:
    """Return the active `answered` row for `qid`, or None (never returns `needs-read-back`)."""
    cur = settle_qid(facts, qid)
    return cur if cur and cur.get('status') == 'answered' else None


def _reconcile_late_failures_in_tx(store, conn, cat: QuestionCatalog, facts: list[dict],
                                   failed_ids: frozenset[str], now: datetime | None = None) -> bool:
    """Invalidate any currently-answered fact whose `readback_ref` later failed at the carrier.

    Appends one `status='needs-read-back'` row (preserving full history), bumps the block publish version
    in the same transaction, and is idempotent across retries.
    """
    if not failed_ids or not facts:
        return False
    changed = False
    max_seq = max((int(f.get('event_seq') or 0) for f in facts), default=0)
    qids = sorted({f.get('qid') for f in facts if f.get('qid')})
    for qid in qids:
        cur = _settled_answer(facts, qid)
        if not cur or cur.get('proof') != 'readback':
            continue
        rb_ref = str(cur.get('readback_ref') or '').strip()
        if not rb_ref or rb_ref not in failed_ids:
            continue
        max_seq = max(max_seq + 1, int(cur.get('event_seq') or 0) + 1)
        row_data = {
            'qid': qid,
            'field': cur.get('field') or cat.q.get(qid, {}).get('field', qid),
            'value': '',
            'value_norm': '',
            'status': 'needs-read-back',
            'proof': '',
            'confidence': 0.0,
            'words': f'read-back {rb_ref} failed at carrier',
            'channel': 'reconciler',
            'ref': f"delivery_failed:{rb_ref}:{cur['id']}",
            'by_owner': False,
            'invalidates': cur['id'],
            'readback_ref': rb_ref,
            'event_seq': max_seq,
            'event_at': _iso(now),
            'catalog_version': cat.version,
        }
        src = {'channel': 'sms', 'ref': rb_ref, 'confidence': 1.0, 'words': 'read-back delivery failed'}
        try:
            store.create('owner_fact', row_data, by='system', source=src, agent=False, route=True, conn=conn)
            changed = True
        except sqlite3.IntegrityError:
            pass
    if changed:
        _bump_block_version(conn, store.tenant)
    return changed


def _reconcile_late_failures(store, *, sync_block: bool = True) -> bool:
    """Reconcile carrier failures arriving after filing. No-op when feed is off or nothing matches."""
    if off_reason(store) is not None:
        return False
    transport, _ = _transport.load(store.tenant)
    if not transport or not transport['failed_delivery_ids']:
        return False
    failed_ids = transport['failed_delivery_ids']
    facts = _all_facts(store, reconcile=False)
    qids = {f.get('qid') for f in facts if f.get('qid')}
    needs_work = any(
        (cur := _settled_answer(facts, qid)) is not None
        and cur.get('proof') == 'readback'
        and str(cur.get('readback_ref') or '').strip() in failed_ids
        for qid in qids
    )
    if not needs_work:
        return False
    cat = load_catalog()
    with _feed_write_tx(store, raise_if_off=False) as conn:
        if conn is None:
            return False
        _ensure_unique_ref_index(conn)
        tx_transport, _ = _transport.load(store.tenant)
        tx_failed = tx_transport['failed_delivery_ids'] if tx_transport else failed_ids
        facts_tx = _all_facts(store, conn=conn, reconcile=False)
        changed = _reconcile_late_failures_in_tx(store, conn, cat, facts_tx, tx_failed)
    if changed and sync_block:
        _sync_owner_facts_block(store, cat)
    return changed


def _candidate_for(cat: QuestionCatalog, facts: list[dict], qid: str) -> dict | None:
    """Newest owner-stated confirm value not yet answered, invalidated, withdrawn, rejected, or consumed."""
    raw_qrows = [f for f in facts if f.get('qid') == qid]
    if not raw_qrows:
        return None
    qrows = [f for _, f in sorted(enumerate(raw_qrows), key=lambda p: (int(p[1].get('event_seq') or 0), p[0]))]
    gone = _retracted_lineage(qrows)
    used = {f.get('built_from') for f in qrows if f.get('built_from')}
    for f in reversed(qrows):
        fid = f.get('id')
        st = f.get('status')
        if st == 'retracted':
            return None
        if fid in gone:
            continue
        if st in ('needs-read-back', 'answered'):
            return None
        if st == 'confirm' and f.get('value') and f.get('by_owner') and fid not in used:
            if cat.one_value(qid, str(f['value'])):
                return f
    return None


def _build_owner_facts_block_bytes(cat: QuestionCatalog, facts: list[dict], events: list[dict],
                                   *, booking_enabled: bool | None = None,
                                   in_app_only: bool = False) -> bytes:
    """Render deterministic UTF-8 bytes for `owner-facts-block.md` from one consistent DB snapshot."""
    lines = [
        '## OWNER FACTS',
        '_Authoritative owner-confirmed answers from business.db (`owner_fact`). Do not re-ask answered items._',
        '',
    ]
    answered_any = False
    for qid in cat.pilot_qids():
        cur = _settled_answer(facts, qid)
        if cur:
            answered_any = True
            val = _one_line_plain(cur.get('value'))
            at_s = _one_line_plain(cur.get('at'))
            pf_s = _one_line_plain(cur.get('proof'))
            lines.append(f"- `{qid}`: {val} _(confirmed {at_s}, proof={pf_s})_")
        for fu in cat.followups_for(qid):
            fcur = _settled_answer(facts, fu['id'])
            if fcur:
                answered_any = True
                fval = _one_line_plain(fcur.get('value'))
                fat_s = _one_line_plain(fcur.get('at'))
                fpf_s = _one_line_plain(fcur.get('proof'))
                lines.append(f"- `{fu['id']}`: {fval} _(confirmed {fat_s}, proof={fpf_s})_")
    if not answered_any:
        lines.append('- _(no owner-confirmed facts recorded yet)_')

    nxt = _compute_next(cat, facts, events, n=2, booking_enabled=booking_enabled, in_app_only=in_app_only)
    if nxt:
        lines.append('')
        lines.append('### Next questions (ask at most 1 folded into a reply you are already sending)')
        for item in nxt:
            lines.append(f"- `{item['qid']}` [{item['status']}]: {_one_line_plain(item['ask'])}")
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _disk_file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _legacy_block_version(facts: list[dict]) -> int:
    """Version seed (>= 1) for a database created before `owner_facts_block_state` existed."""
    return max(1, sum(1 for f in facts if f.get('status') == 'answered'))


def _is_block_pending(store, conn, cat: QuestionCatalog, facts: list[dict], events: list[dict],
                      booking_enabled: bool | None = None) -> tuple[bool, int, int]:
    """Check inside an open DB transaction whether `owner-facts-block.md` still needs publishing.
    Never acquires the file lock (preserves flock -> sqlite lock order)."""
    db_ver, pub_ver = _read_block_versions(store, conn=conn)
    if db_ver == 0 or db_ver > pub_ver:
        return True, db_ver, pub_ver
    out_path = Path(store.path).parent / 'owner-facts-block.md'
    expected_hash = hashlib.sha256(
        _build_owner_facts_block_bytes(
            cat, facts, events, booking_enabled=booking_enabled, in_app_only=_is_in_app_tenant(store.tenant)
        )
    ).hexdigest()
    return (_disk_file_sha256(out_path) != expected_hash), db_ver, pub_ver


def _unpack_sync(res) -> tuple[Path | None, bool, str]:
    if isinstance(res, tuple) and len(res) == 3:
        return res
    return (res if isinstance(res, Path) else None), False, ''


def _attach_block_status(out: dict, pending: bool, reason: str) -> dict:
    out['block_pending'] = bool(pending)
    if pending:
        out['block_pending_reason'] = reason
    return out


def _ensure_last_commit_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS owner_facts_last_commit ("
        "tenant TEXT PRIMARY KEY, "
        "qid TEXT NOT NULL, "
        "op TEXT NOT NULL, "
        "ref TEXT NOT NULL, "
        "if_match TEXT NOT NULL, "
        "record_id TEXT NOT NULL, "
        "db_version INTEGER NOT NULL, "
        "publish_failed INTEGER NOT NULL DEFAULT 0)"
    )


def _record_last_commit(conn, tenant: str, *, qid: str, op: str, ref: str,
                        if_match: str, record_id: str, db_version: int) -> None:
    _ensure_last_commit_table(conn)
    conn.execute(
        "INSERT INTO owner_facts_last_commit "
        "(tenant, qid, op, ref, if_match, record_id, db_version, publish_failed) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 0) "
        "ON CONFLICT(tenant) DO UPDATE SET "
        "qid=excluded.qid, op=excluded.op, ref=excluded.ref, if_match=excluded.if_match, "
        "record_id=excluded.record_id, db_version=excluded.db_version, publish_failed=0",
        (tenant, qid, op, ref, if_match, record_id, int(db_version)),
    )


def _read_last_commit(conn, tenant: str) -> dict | None:
    try:
        row = conn.execute(
            "SELECT qid, op, ref, if_match, record_id, db_version, publish_failed "
            "FROM owner_facts_last_commit WHERE tenant = ?",
            (tenant,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    return {
        'qid': row[0],
        'op': row[1],
        'ref': row[2],
        'if_match': row[3],
        'record_id': row[4],
        'db_version': int(row[5] or 0),
        'publish_failed': bool(row[6]),
    }


def _mark_last_commit_publish_failed(store, db_ver: int = 0) -> None:
    """Record that the exact committed block version `db_ver` failed to publish (distinguishes a real
    post-commit failure retry from a concurrent racing process that has not finished publishing yet).
    When no version is known (`db_ver <= 0`), skip the mark so an unversioned sync error never marks an
    unrelated commit as failed."""
    if db_ver <= 0:
        return
    _LAST_PUBLISH_FAIL_VER[str(store.path)] = db_ver
    # Best-effort persist in SQLite tied to the EXACT commit version (survives restart when filesystem failed)
    try:
        with store._tx() as conn:
            _ensure_last_commit_table(conn)
            conn.execute(
                "UPDATE owner_facts_last_commit SET publish_failed = 1 "
                "WHERE tenant = ? AND db_version = ?",
                (store.tenant, int(db_ver)),
            )
    except Exception:  # noqa: BLE001
        pass
    # Best-effort persist marker file tied to the EXACT commit version (survives restart when SQLite publish-mark failed)
    try:
        p = Path(store.path).parent / '.owner-facts-block.pending'
        fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix='.owner-facts-pending.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(f'{db_ver}\n')
            os.chmod(tmp, 0o644)
            os.replace(tmp, p)
        except Exception:  # noqa: BLE001
            if os.path.exists(tmp):
                try:
                    os.rename(tmp, tmp + '.aborted')
                except OSError:
                    pass
    except Exception:  # noqa: BLE001
        pass


def _is_commit_publish_failed(store, lc: dict) -> bool:
    if lc.get('publish_failed'):
        return True
    if _LAST_PUBLISH_FAIL_VER.get(str(store.path)) == lc['db_version']:
        return True
    try:
        p = Path(store.path).parent / '.owner-facts-block.pending'
        if p.is_file():
            raw = p.read_text(encoding='utf-8').strip()
            if raw.isdigit() and int(raw) == lc['db_version']:
                return True
    except OSError:
        pass
    return False


def _public_fact(row: dict) -> dict:
    """Strip internal tracking fields (underscore-prefixed) before returning a fact/retract row to callers."""
    return {k: v for k, v in row.items() if not k.startswith('_')}


def _sync_owner_facts_block(store, cat: QuestionCatalog | None = None,
                            booking_enabled: bool | None = None,
                            *, commit_ver: int = 0) -> tuple[Path | None, bool, str]:
    """Publish `<db_dir>/owner-facts-block.md` whenever feed is ON and either `db_version > published_version`,
    the DB has no version table yet (legacy DB -> seeded >= 1 and published once), or the on-disk file is
    missing / differs by content hash from what the DB says should stand there.

    Serialized under cross-process `flock` so an older version can never overwrite a newer one (lock order is
    always `flock -> sqlite`). Never raises ANY error after a DB commit (filesystem, DB read, or publish-mark
    DB write): logs a warning, leaves the publish mark open, and returns `(None, True, plain_reason)` so
    callers always return their committed result. With the feed OFF nothing is written and the mark stays open.
    """
    stage = 'off_check'
    snap_db = int(commit_ver or 0)
    try:
        if off_reason(store) is not None:
            return None, False, ''
        stage = 'catalog_load'
        cat = cat or load_catalog()
        out_dir = Path(store.path).parent
        out_path = out_dir / 'owner-facts-block.md'

        # Fast read-only pre-check (no flock, no write) when version is current AND disk content hash matches DB.
        stage = 'fast_precheck_read'
        in_app_only = _is_in_app_tenant(store.tenant)
        with store._read() as conn:
            db_ver, pub_ver = _read_block_versions(store, conn=conn)
            if db_ver > 0 and db_ver <= pub_ver:
                facts = _all_facts(store, conn=conn, reconcile=False)
                events = _all_events(store, conn=conn)
                expected_hash = hashlib.sha256(
                    _build_owner_facts_block_bytes(
                        cat, facts, events, booking_enabled=booking_enabled, in_app_only=in_app_only
                    )
                ).hexdigest()
                if _disk_file_sha256(out_path) == expected_hash:
                    return out_path, False, ''

        stage = 'lock_acquire'
        out_dir.mkdir(parents=True, exist_ok=True)
        lock_path = out_dir / '.owner-facts-block.lock'
        with open(lock_path, 'a+', encoding='utf-8') as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                stage = 'off_recheck'
                if off_reason(store) is not None:
                    return None, False, ''
                stage = 'snapshot_read'
                with store._read() as conn:
                    snap_db, snap_pub = _read_block_versions(store, conn=conn)
                    facts = _all_facts(store, conn=conn, reconcile=False)
                    events = _all_events(store, conn=conn)
                expected_bytes = _build_owner_facts_block_bytes(
                    cat, facts, events, booking_enabled=booking_enabled, in_app_only=in_app_only
                )
                expected_hash = hashlib.sha256(expected_bytes).hexdigest()
                disk_hash = _disk_file_sha256(out_path)

                if snap_db > 0 and snap_db <= snap_pub and disk_hash == expected_hash:
                    return out_path, False, ''

                target_db = snap_db if snap_db > 0 else _legacy_block_version(facts)

                stage = 'off_recheck_before_write'
                if off_reason(store) is not None:
                    return None, False, ''

                if disk_hash != expected_hash or snap_db > snap_pub or snap_db == 0:
                    stage = 'file_write_replace'
                    fd, tmp = tempfile.mkstemp(dir=str(out_dir), prefix='.owner-facts-block.', suffix='.tmp')
                    try:
                        with os.fdopen(fd, 'wb') as f:
                            f.write(expected_bytes)
                        os.chmod(tmp, 0o644)
                        os.replace(tmp, out_path)
                    except Exception:
                        if os.path.exists(tmp):
                            try:
                                os.rename(tmp, tmp + '.aborted')
                            except OSError:
                                pass
                        raise
                stage = 'mark_published'
                _mark_block_published(store, target_db)
            finally:
                try:
                    fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
                except OSError as unlock_exc:
                    logger.warning(
                        'onboarding_feed: failed to unlock owner-facts-block lock for tenant=%s: %s',
                        store.tenant,
                        unlock_exc,
                    )
    except Exception as exc:  # noqa: BLE001 — post-commit publish must never turn a committed write into an error
        target_fail_ver = commit_ver or snap_db
        if target_fail_ver > 0:
            _mark_last_commit_publish_failed(store, target_fail_ver)
        logger.warning(
            'onboarding_feed: failed to publish owner-facts-block for tenant=%s (%s): %s',
            store.tenant,
            stage,
            exc,
        )
        return (
            None,
            True,
            f'owner-facts-block publish pending ({stage}: {type(exc).__name__}); will retry on next read or write',
        )
    _LAST_PUBLISH_FAIL_VER.pop(str(store.path), None)
    return out_path, False, ''


def _render_owner_facts_block(store, cat: QuestionCatalog, booking_enabled: bool | None = None,
                              *, reconcile: bool = True) -> Path | None:
    if reconcile:
        _reconcile_late_failures(store, sync_block=False)
    path, _pending, _reason = _unpack_sync(_sync_owner_facts_block(store, cat, booking_enabled=booking_enabled))
    return path


def _compute_next(cat: QuestionCatalog, facts: list[dict], events: list[dict], *, n: int = 2,
                  booking_enabled: bool | None = None, now: datetime | None = None,
                  in_app_only: bool = False) -> list[dict]:
    now_dt = now or datetime.now(timezone.utc)
    ask_counts: dict[str, int] = {}
    for e in events:
        if e.get('_type') == 'question_asked' and e.get('qid'):
            ask_counts[e['qid']] = ask_counts.get(e['qid'], 0) + 1

    # Always include the pilot questions plus unlocked follow-ups whose parent is answered
    ordered_qids: list[str] = []
    for pqid in cat.pilot_qids():
        ordered_qids.append(pqid)
        if _settled_answer(facts, pqid) is not None:
            for fu in cat.followups_for(pqid):
                ordered_qids.append(fu['id'])

    items: list[dict] = []
    for qid in ordered_qids:
        if in_app_only and _tap_refusal_reason(cat, qid) is not None:
            continue  # money, logins, legal names, and outbound-messaging questions stay out of the in-app list
        q = cat.q[qid]
        if booking_enabled is False and q.get('gate') == 'booking':
            continue  # Rule 3: booking.* is not-applicable without a message
        cur = settle_qid(facts, qid)
        status = 'open'
        we_hold = None
        ans_cur = None
        if cur is not None and cur.get('status') == 'answered':
            ttl = q.get('ttl_days')
            cdt = _parse_iso(cur.get('at'))
            if ttl and cdt and (now_dt - cdt).days > int(ttl):
                status = 'stale'
                we_hold = cur.get('value')
                ans_cur = cur
            else:
                continue  # answered and fresh -> never asked again
        elif cur is not None and cur.get('status') == 'needs-read-back':
            status = 'needs-read-back'
        else:
            cand = _candidate_for(cat, facts, qid)
            if cand is not None:
                status = 'confirm'
                we_hold = cand.get('value')
        asked_n = ask_counts.get(qid, 0)
        if status in ('open', 'confirm') and asked_n >= PARK_AFTER_ASKS:
            continue  # parked after 3 unanswered asks
        # Rule 4: if we already hold a value, ask "We have X. Is that right?" instead of open question
        ask_text = cat.confirm_template.format(value=_one_line_plain(we_hold)) if we_hold else q['ask']
        bonus = {'stale': -1.0, 'needs-read-back': -0.5, 'confirm': -0.5, 'open': 0.0}[status]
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
            'current_fact_id': ans_cur['id'] if ans_cur else 'none',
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
    in_app = _is_in_app_tenant(store.tenant)
    _reconcile_late_failures(store, sync_block=False)
    _bp, pending, pending_reason = _unpack_sync(_sync_owner_facts_block(store, cat, booking_enabled=booking_enabled))
    facts = _all_facts(store, reconcile=False)
    events = _all_events(store)
    eff_channel = 'app' if in_app and channel in ('sms', 'app') else channel
    return _attach_block_status({
        'tenant': store.tenant,
        'channel': eff_channel,
        **_text_mode_fields(store.tenant),
        'questions': _compute_next(
            cat, facts, events, n=n, booking_enabled=booking_enabled, now=now, in_app_only=in_app
        ),
    }, pending, pending_reason)


def list_facts(store, *, booking_enabled: bool | None = None) -> dict:
    require_enabled(store)
    cat = load_catalog()
    in_app = _is_in_app_tenant(store.tenant)
    _reconcile_late_failures(store, sync_block=False)
    _bp, pending, pending_reason = _unpack_sync(_sync_owner_facts_block(store, cat, booking_enabled=booking_enabled))
    facts = _all_facts(store, reconcile=False)
    events = _all_events(store)
    ask_counts: dict[str, int] = {}
    for e in events:
        if e.get('_type') == 'question_asked' and e.get('qid'):
            ask_counts[e['qid']] = ask_counts.get(e['qid'], 0) + 1

    settled = {}
    statuses = {}
    for qid in cat.pilot_qids():
        if in_app and _tap_refusal_reason(cat, qid) is not None:
            continue
        q = cat.q[qid]
        if booking_enabled is False and q.get('gate') == 'booking':
            statuses[qid] = 'not-applicable'
            continue
        cur = settle_qid(facts, qid)
        if cur and cur.get('status') == 'answered':
            settled[qid] = cur
            statuses[qid] = 'answered'
        elif cur and cur.get('status') == 'needs-read-back':
            statuses[qid] = 'needs-read-back'
        elif ask_counts.get(qid, 0) >= PARK_AFTER_ASKS:
            statuses[qid] = 'parked'
        elif _candidate_for(cat, facts, qid):
            statuses[qid] = 'confirm'
        else:
            statuses[qid] = 'open'
        for fu in cat.followups_for(qid):
            fqid = fu['id']
            if in_app and _tap_refusal_reason(cat, fqid) is not None:
                continue
            if booking_enabled is False and fu.get('gate') == 'booking':
                statuses[fqid] = 'not-applicable'
                continue
            fcur = settle_qid(facts, fqid)
            if fcur and fcur.get('status') == 'answered':
                settled[fqid] = fcur
                statuses[fqid] = 'answered'
            elif fcur and fcur.get('status') == 'needs-read-back':
                statuses[fqid] = 'needs-read-back'
    return _attach_block_status({
        'tenant': store.tenant,
        'catalog_version': cat.version,
        **_text_mode_fields(store.tenant),
        'settled': settled,
        'statuses': statuses,
        'total_rows': len(facts),
    }, pending, pending_reason)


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
    req_msg_id = str(body.get('message_id') or '').strip() or None
    with _feed_write_tx(store) as conn:
        _ensure_unique_ref_index(conn)
        facts = _all_facts(store, conn=conn, reconcile=False)
        tx_transport, _ = _transport.load(store.tenant)
        if tx_transport and tx_transport['failed_delivery_ids']:
            if _reconcile_late_failures_in_tx(store, conn, cat, facts, tx_transport['failed_delivery_ids'], now=now):
                facts = _all_facts(store, conn=conn, reconcile=False)
        require_enabled(store)
        cand = _candidate_for(cat, facts, qid)
        text = cat.confirm_template.format(value=_one_line_plain(cand['value'])) if cand else cat.q[qid]['ask']
        events = _all_events(store, conn=conn)
        fact_tip = facts[-1]['id'] if facts else ''
        fact_count = len(facts)
        reused = False
        if req_msg_id is not None:
            # Caller-supplied message_id is ALWAYS the identity of that ask (regardless of block state,
            # reads, recovery, or restart). Same content -> replay once; other content -> 409.
            prev_ev = next((e for e in events if str(e.get('message_id') or '') == req_msg_id), None)
            if prev_ev is not None:
                same_ask = (
                    prev_ev.get('_type') == 'question_asked'
                    and prev_ev.get('qid') == qid
                    and prev_ev.get('channel') == channel
                    and prev_ev.get('to') == norm_to
                    and prev_ev.get('text') == text
                )
                if not same_ask:
                    raise QuestionError(
                        409,
                        'message_id_conflict',
                        f'message_id {req_msg_id!r} was already used with different request content',
                    )
                msg_id = str(prev_ev['message_id'])
                at = str(prev_ev['at'])
                reused = True
        else:
            is_pending, _cur_db, cur_pub = _is_block_pending(store, conn, cat, facts, events)
            q_events = [e for e in events if e.get('qid') == qid]
            last_ev = q_events[-1] if q_events else None
            if (
                is_pending
                and last_ev is not None
                and last_ev.get('_type') == 'question_asked'
                and (int(last_ev.get('_db_ver') or 0) > cur_pub or bool(last_ev.get('_pending_sync')))
                and last_ev.get('channel') == channel
                and last_ev.get('to') == norm_to
                and last_ev.get('text') == text
                and last_ev.get('_fact_tip') == fact_tip
                and last_ev.get('_fact_count') == fact_count
            ):
                msg_id = str(last_ev['message_id'])
                at = str(last_ev['at'])
                reused = True
        if not reused:
            is_pending_now, _cur_db, _cur_pub = _is_block_pending(store, conn, cat, facts, events)
            msg_id = req_msg_id or f'ask-{uuid.uuid4().hex[:12]}'
            at = _iso(now)
            new_db_ver = _bump_block_version(conn, store.tenant)
            store.note_activity(
                collection='owner_fact',
                record_id=None,
                type_='question_asked',
                by=by,
                diff={
                    'message_id': msg_id,
                    'qid': qid,
                    'channel': channel,
                    'to': norm_to,
                    'text': text,
                    'at': at,
                    '_db_ver': new_db_ver,
                    '_fact_tip': fact_tip,
                    '_fact_count': fact_count,
                    '_pending_sync': bool(is_pending_now),
                },
                conn=conn,
            )
    _bp, pending, pending_reason = _unpack_sync(_sync_owner_facts_block(store, cat))
    out = {'message_id': msg_id, 'qid': qid, 'channel': channel, 'to': norm_to, 'text': text, 'at': at}
    if reused:
        out['replayed'] = True
    return _attach_block_status(out, pending, pending_reason)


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
    req_msg_id = str(body.get('message_id') or '').strip() or None

    choice = body.get('choice')
    with _feed_write_tx(store) as conn:
        _ensure_unique_ref_index(conn)
        facts = _all_facts(store, conn=conn, reconcile=False)
        tx_transport, _ = _transport.load(store.tenant)
        if tx_transport and tx_transport['failed_delivery_ids']:
            if _reconcile_late_failures_in_tx(store, conn, cat, facts, tx_transport['failed_delivery_ids'], now=now):
                facts = _all_facts(store, conn=conn, reconcile=False)
        require_enabled(store)
        events = _all_events(store, conn=conn)
        prev_ev = (
            next((e for e in events if str(e.get('message_id') or '') == req_msg_id), None)
            if req_msg_id is not None
            else None
        )

        cand = None
        no_cand = False
        value, cand_id = '', None
        if choice is not None:
            c = cat.as_choice(qid, choice)
            if c is None:
                raise QuestionError(422, 'invalid_choice', f'Choice {choice!r} is not in catalog for {qid}')
            value, cand_id = c['id'], None
        else:
            cand = _candidate_for(cat, facts, qid)
            if cand is not None:
                value, cand_id = str(cand['value']), cand['id']
            else:
                # From needs-read-back (previous read-back failed at carrier), allow a direct new read-back
                # of the stored owner value so the owner does not have to repeat it.
                cur = settle_qid(facts, qid)
                inv = None
                if cur is not None and cur.get('status') == 'needs-read-back':
                    inv_id = cur.get('invalidates')
                    inv = next((f for f in facts if f.get('id') == inv_id), None)
                if (inv is None or inv.get('status') != 'answered' or not inv.get('by_owner')
                        or not inv.get('value') or not cat.one_value(qid, str(inv['value']))):
                    if prev_ev is None:
                        raise QuestionError(422, 'no_candidate', f'No stored owner value to read back for {qid}')
                    no_cand = True
                else:
                    value = str(inv['value'])
                    cand_id = inv.get('built_from') or inv['id']
                    cand = inv

        if not no_cand:
            exact = bool(
                (choice is None and cand is not None and cand.get('agreed'))
                or (cand_id and any(f.get('built_from') == cand_id and f.get('agreed') for f in facts))
            )
            text = cat.readback_text(qid, value, exact=exact)
            if not text:
                raise QuestionError(422, 'cannot_readback', 'Value cannot be read back safely as a single fact')
        else:
            exact = False
            text = ''

        fact_tip = facts[-1]['id'] if facts else ''
        fact_count = len(facts)
        reused = False
        if prev_ev is not None:
            # Caller-supplied message_id is ALWAYS the identity of that read-back. Same content -> replay; other -> 409.
            if no_cand:
                same_rb = (
                    prev_ev.get('_type') == 'question_readback'
                    and prev_ev.get('qid') == qid
                    and prev_ev.get('channel') == channel
                    and prev_ev.get('to') == norm_to
                    and prev_ev.get('_req_choice') is None
                )
            else:
                same_rb = (
                    prev_ev.get('_type') == 'question_readback'
                    and prev_ev.get('qid') == qid
                    and prev_ev.get('channel') == channel
                    and prev_ev.get('to') == norm_to
                    and prev_ev.get('value') == value
                    and bool(prev_ev.get('exact', False)) == exact
                    and prev_ev.get('text') == text
                )
            if not same_rb:
                raise QuestionError(
                    409,
                    'message_id_conflict',
                    f'message_id {req_msg_id!r} was already used with different request content',
                )
            msg_id = str(prev_ev['message_id'])
            at = str(prev_ev['at'])
            value = str(prev_ev['value'])
            exact = bool(prev_ev.get('exact', False))
            text = str(prev_ev['text'])
            reused = True
        elif req_msg_id is None:
            is_pending, cur_db, cur_pub = _is_block_pending(store, conn, cat, facts, events)
            q_events = [e for e in events if e.get('qid') == qid]
            last_ev = q_events[-1] if q_events else None
            if (
                is_pending
                and last_ev is not None
                and last_ev.get('_type') == 'question_readback'
                and (int(last_ev.get('_db_ver') or 0) > cur_pub or bool(last_ev.get('_pending_sync')))
                and last_ev.get('channel') == channel
                and last_ev.get('to') == norm_to
                and last_ev.get('value') == value
                and bool(last_ev.get('exact', False)) == exact
                and last_ev.get('text') == text
                and last_ev.get('_fact_tip') == fact_tip
                and last_ev.get('_fact_count') == fact_count
            ):
                msg_id = str(last_ev['message_id'])
                at = str(last_ev['at'])
                reused = True
        if not reused:
            is_pending_now, cur_db, _cur_pub = _is_block_pending(store, conn, cat, facts, events)
            msg_id = req_msg_id or f'rb-{uuid.uuid4().hex[:12]}'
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
                    '_req_choice': None if choice is None else value,
                    '_db_ver': cur_db,
                    '_fact_tip': fact_tip,
                    '_fact_count': fact_count,
                    '_pending_sync': bool(is_pending_now),
                },
                conn=conn,
            )
    _bp, pending, pending_reason = _unpack_sync(_sync_owner_facts_block(store, cat))
    out = {'message_id': msg_id, 'qid': qid, 'channel': channel, 'to': norm_to, 'value': value,
           'exact': exact, 'text': text, 'at': at}
    if reused:
        out['replayed'] = True
    return _attach_block_status(out, pending, pending_reason)


def answer_from_message(store, body: dict | None, *, if_match: str | None, by: str, agent: bool = True,
                        now: datetime | None = None) -> dict:
    """THE one server answer function (design §2 & §4; host 098/099; sms-host 100).

    Caller names ONLY a router-assigned `delivery_id` + `If-Match`. Both outbound read-backs and inbound owner
    messages are read from the read-only router transport record (`/run/jambot-sms-transport/sms.jsonl`), never
    from caller-supplied text or sender fields. All reads, order checks, and inserts run inside one SQLite
    `BEGIN IMMEDIATE` transaction (`store._tx()`) with DB unique index enforcement.
    """
    require_enabled(store)
    if not isinstance(body, dict):
        raise QuestionError(422, 'delivery_id_required', 'Send {"delivery_id": "<provider delivery id>"}')
    delivery_id = str(body.get('delivery_id') or '').strip()
    if not delivery_id:
        raise QuestionError(422, 'delivery_id_required', 'Send {"delivery_id": "<provider delivery id>"}')
    cat = load_catalog()
    booking_enabled = body.get('booking_enabled')

    # Pre-lock availability check (never holds DB write lock; decision is made strictly on the in-tx re-read below)
    pre_transport, pre_why = _transport.load(store.tenant)
    if pre_transport is None:
        raise QuestionError(503, 'transport_unavailable', f'SMS transport record unavailable: {pre_why}')

    with _feed_write_tx(store) as conn:
        _ensure_unique_ref_index(conn)
        # Re-read the transport record AFTER acquiring the SQLite BEGIN IMMEDIATE write lock and decide on this copy only
        transport, t_why = _transport.load(store.tenant)
        if transport is None:
            raise QuestionError(503, 'transport_unavailable', f'SMS transport record unavailable: {t_why}')
        require_enabled(store)
        messages = transport['messages']
        failed_ids = transport['failed_delivery_ids']
        conflicted_ids = transport['conflicted_ids']
        broken_lines = transport['broken_lines']

        facts = _all_facts(store, conn=conn, reconcile=False)
        if _reconcile_late_failures_in_tx(store, conn, cat, facts, failed_ids, now=now):
            facts = _all_facts(store, conn=conn, reconcile=False)
        events = _all_events(store, conn=conn)

        if delivery_id in conflicted_ids:
            raise QuestionError(409, 'conflicting_transport_record',
                                f'Conflicting transport rows for delivery_id {delivery_id!r}')

        idx = next((i for i, m in enumerate(messages)
                    if m['dir'] == 'in' and m['delivery_id'] == delivery_id), None)
        if idx is None:
            raise QuestionError(404, 'delivery_not_found', f'No inbound transport record for delivery_id {delivery_id!r}')
        msg = messages[idx]
        if msg.get('masked') is True:
            raise QuestionError(422, 'masked_owner_words',
                                'Owner message was altered by masking and cannot prove a value: read back again')
        text = str(msg.get('text') or '').strip()
        if not text:
            raise QuestionError(422, 'words_required', 'Inbound message has no words')
        if has_secret(text):
            raise QuestionError(422, 'secret_refused', 'Refused: password, key, or bank detail')

        sender = msg['from']
        biz_line = msg['to']
        msg_dt = msg['_dt']
        msg_seq = _transport_seq(msg, idx)

        # Prior outbound transport record sent from THIS exact business line to THIS exact phone strictly before this message
        prior_out = [
            (i, m) for i, m in enumerate(messages[:idx])
            if m['dir'] == 'out' and m['to'] == sender and m['from'] == biz_line
        ]
        if not prior_out:
            raise QuestionError(404, 'no_prior_question', 'No router-logged outbound question on this line before that message')
        out_idx, last_out = prior_out[-1]

        if last_out['delivery_id'] in conflicted_ids:
            raise QuestionError(409, 'conflicting_transport_record',
                                f'Conflicting transport rows for read-back {last_out["delivery_id"]!r}')

        # If the outbound question / read-back later failed at the carrier, a yes after it proves nothing.
        if last_out['delivery_id'] in failed_ids:
            raise QuestionError(409, 'readback_delivery_failed',
                                'The outbound read-back or question failed at the carrier: send it again')

        # A broken line AFTER the outbound read-back row could be a missing failure or correction row: refuse (503).
        # Broken lines BEFORE the read-back row do not affect this proof.
        if any(ln > last_out['_line'] for ln in broken_lines):
            raise QuestionError(503, 'transport_broken_line',
                                'A broken line appeared in the transport record after the read-back; try again later')

        # Resolve which catalog question and whether `last_out` is a verified server read-back
        parsed_rb = cat.parse_said_readback(last_out['text'])
        matched_rb_act = None
        if parsed_rb is not None:
            rb_qid, rb_val, rb_exact = parsed_rb
            matched_rb_act = next(
                (e for e in reversed(events)
                 if e.get('_type') == 'question_readback'
                 and e.get('qid') == rb_qid
                 and e.get('to') == sender
                 and str(e.get('text') or '').strip() == last_out['text'].strip()
                 and bool(e.get('exact', False)) == rb_exact),
                None,
            )
            qid = rb_qid
            is_valid_readback = (not last_out.get('masked')) and (
                matched_rb_act is not None or (not rb_exact and cat.is_checkable_value(rb_qid, rb_val))
            )
        else:
            rb_val, rb_exact, is_valid_readback = None, False, False
            # Match outbound text against catalog ask or a server-prepared question_asked activity row
            qid = cat.asked_qid_from_text(last_out['text'])
            if qid is None:
                matched_ask = next(
                    (e for e in reversed(events)
                     if e.get('_type') == 'question_asked'
                     and e.get('to') == sender
                     and str(e.get('text') or '').strip() == last_out['text'].strip()),
                    None,
                )
                qid = matched_ask['qid'] if matched_ask else None
        if not qid or qid not in cat.q:
            raise QuestionError(404, 'no_prior_question', 'Last outbound transport message is not a known catalog question')

        # Pending-publish retry replay: if a previous identical call already committed this delivery_id
        # against the same If-Match, and its post-commit publish/mark is still pending (db_ver > pub_ver),
        # replay that committed result cleanly instead of returning 409.
        replayed_fact = None
        commit_ver = 0
        is_pending_now, _cur_db, cur_pub = _is_block_pending(
            store, conn, cat, facts, events, booking_enabled=booking_enabled
        )
        if is_pending_now and if_match:
            lc = _read_last_commit(conn, store.tenant)
            if (
                lc is not None
                and lc['op'] == 'answer'
                and lc['qid'] == qid
                and lc['ref'] == delivery_id
                and lc['if_match'] == if_match.strip()
                and lc['db_version'] > cur_pub
                and _is_commit_publish_failed(store, lc)
            ):
                q_facts = [f for f in facts if f.get('qid') == qid]
                if q_facts and q_facts[-1].get('id') == lc['record_id']:
                    replayed_fact = q_facts[-1]

        if replayed_fact is None:
            # If-Match concurrency check
            cur = _settled_answer(facts, qid)
            expected_match = cur['id'] if cur else 'none'
            if not if_match or if_match.strip() != expected_match:
                raise QuestionError(409, 'if_match_conflict',
                                    f'If-Match must be {expected_match!r} (got {if_match!r})',
                                    expected=expected_match)

            # Replay / chronological ordering guard: message or a newer message already filed for this qid
            if any(f.get('qid') == qid and (f.get('ref') == delivery_id or int(f.get('event_seq') or 0) >= msg_seq) for f in facts):
                raise QuestionError(409, 'message_already_used', 'This message or a newer one was already filed for this question')

            # Thanks directly after a yes on the same line -> 200 idle, store nothing
            if is_thanks(text) and cur is not None and cur.get('proof') == 'readback':
                cur_ref = cur.get('ref')
                cur_idx = next(
                    (i for i, m in enumerate(messages[:idx])
                     if m['dir'] == 'in' and m['delivery_id'] == cur_ref and m['from'] == sender and m['to'] == biz_line),
                    None,
                )
                if cur_idx is not None:
                    between = [m for m in messages[cur_idx + 1:idx] if _same_thread(m, sender, biz_line)]
                    if not between:
                        return {'status': 'idle', 'reason': 'only a thanks after the yes: nothing to store', 'fact': None}

            # Verify owner phone proof from the router's carrier sender (365-day expiry + verified_at pre-date)
            proof_status, proof_reason, _vdt = _vo.verify_phone_proof(sender, event_at=msg_dt, now=now)
            if proof_status == 'proof_expired':
                raise QuestionError(409, 'proof_expired', proof_reason)
            if proof_status == 'predates_verification':
                raise QuestionError(409, 'predates_verification', proof_reason)
            is_owner = (proof_status == 'yes')

            # 6-hour rule: strictly measured from read-back sent timestamp (`last_out['_dt']`)
            # to the owner's reply timestamp (`msg_dt`), NOT when an agent later files the answer (`now`).
            intervening = [m for m in messages[out_idx + 1:idx] if _same_thread(m, sender, biz_line)]
            out_dt = last_out['_dt']
            within_window = 0 <= (msg_dt - out_dt).total_seconds() <= READBACK_WINDOW_S
            direct_yes = (
                is_owner
                and is_valid_readback
                and not intervening
                and within_window
                and is_clear_yes(text)
            )

            # Overtaken check: any later inbound transport message from the owner on this line after this yes blocks it
            if direct_yes:
                later_in = [
                    m for m in messages[idx + 1:]
                    if m['dir'] == 'in' and m['from'] == sender and m['to'] == biz_line
                ]
                if later_in:
                    raise QuestionError(409, 'overtaken_by_later_message',
                                        'A later owner message arrived after this yes: read the value back again')

            src = {
                'channel': 'sms',
                'ref': delivery_id,
                'confidence': cat.ladder.get('owner_verbatim_own_channel', 0.95) if direct_yes else cat.ladder.get('owner_free_text', 0.75),
                'words': text[:500],
            }

            if direct_yes:
                rb_val_s = str(rb_val)
                cand_id = (matched_rb_act or {}).get('candidate_id') or ''
                needs_second = cat.needs_exact(qid, rb_val_s) and not rb_exact
                if needs_second:
                    row_data = {
                        'qid': qid,
                        'field': cat.q[qid].get('field', qid),
                        'value': rb_val_s,
                        'value_norm': _norm(rb_val_s),
                        'status': 'confirm',
                        'proof': '',
                        'confidence': float(cat.ladder.get('owner_free_text', 0.75)),
                        'words': text,
                        'channel': 'sms',
                        'ref': delivery_id,
                        'by_owner': True,
                        'built_from': cand_id,
                        'readback_ref': last_out['delivery_id'],
                        'agreed': True,
                        'event_seq': msg_seq,
                        'event_at': msg['at'],
                        'catalog_version': cat.version,
                    }
                else:
                    row_data = {
                        'qid': qid,
                        'field': cat.q[qid].get('field', qid),
                        'value': rb_val_s,
                        'value_norm': _norm(rb_val_s),
                        'status': 'answered',
                        'proof': 'readback',
                        'confidence': float(cat.ladder.get('owner_verbatim_own_channel', 0.95)),
                        'words': text,
                        'channel': 'sms',
                        'ref': delivery_id,
                        'by_owner': True,
                        'supersedes': cur['id'] if cur else '',
                        'built_from': cand_id,
                        'readback_ref': last_out['delivery_id'],
                        'agreed': False,
                        'event_seq': msg_seq,
                        'event_at': msg['at'],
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
                    'channel': 'sms',
                    'ref': delivery_id,
                    'by_owner': is_owner,
                    'agreed': False,
                    'event_seq': msg_seq,
                    'event_at': msg['at'],
                    'catalog_version': cat.version,
                }

            try:
                rec = store.create('owner_fact', row_data, by=by, source=src, agent=agent, route=True, conn=conn)
            except sqlite3.IntegrityError:
                raise QuestionError(409, 'message_already_used', 'This message was already filed for this question') from None
            new_db_ver = _bump_block_version(conn, store.tenant)
            commit_ver = new_db_ver
            _record_last_commit(
                conn,
                store.tenant,
                qid=qid,
                op='answer',
                ref=delivery_id,
                if_match=if_match.strip(),
                record_id=rec['id'],
                db_version=new_db_ver,
            )

    block_path, pending, pending_reason = _unpack_sync(
        _sync_owner_facts_block(store, cat, booking_enabled=booking_enabled, commit_ver=commit_ver)
    )
    out_block = str(block_path or (Path(store.path).parent / 'owner-facts-block.md'))

    if replayed_fact is not None:
        fact_out = _public_fact(replayed_fact)
    else:
        fact_out = {'id': rec['id'], **_public_fact(rec['data'])}
    mem_line = (
        f"Owner confirmed {qid} = {_one_line_plain(fact_out['value'])} (via readback {delivery_id})"
        if fact_out['status'] == 'answered'
        else f"Owner replied for {qid}: {_one_line_plain(fact_out.get('value') or fact_out.get('words', '')[:80])} (needs read-back confirmation)"
    )
    out = {
        'status': 'stored',
        'fact': fact_out,
        'memory_line': mem_line,
        'owner_facts_block': out_block,
    }
    if replayed_fact is not None:
        out['replayed'] = True
    return _attach_block_status(out, pending, pending_reason)


def tap_answer(store, qid: str, body: dict | None, *, if_match: str | None = None, by: str = '',
               session: str = '', agent: bool = False, now: datetime | None = None) -> dict:
    """In-app owner tap answer for in-app-only tenants (default: `test-dev`), behind the same default-OFF switch.

    Rules:
      - Non-in-app tenants are refused (`403 text_only_pilot`).
      - Caller must be a signed-in Clerk verified owner (`verified_owner.verify_login_proof`), never an agent/staff/local session.
      - Questions touching money, logins/access, legal names, or outbound messaging are refused (`403 tap_not_allowed`).
      - Requires `If-Match` concurrency header; saved as `proof='tap'`, `channel='app'`, `by_owner=True`.
      - Returns `shown_back` and an immediate `undo` descriptor (`POST /api/biz/v1/questions/<qid>/retract`).
    """
    require_enabled(store)
    if not _is_in_app_tenant(store.tenant):
        raise QuestionError(403, 'text_only_pilot',
                            'In-app tap-to-answer is disabled in the text-only pilot until tap proof exists')
    if agent or session != 'clerk':
        raise QuestionError(403, 'owner_login_required',
                            'In-app answers require a signed-in verified owner Clerk session (never an agent session)')
    login_status, login_reason, _vdt = _vo.verify_login_proof(by, session=session, now=now)
    if login_status == 'proof_expired':
        raise QuestionError(409, 'proof_expired', login_reason)
    if login_status != 'yes':
        raise QuestionError(403, 'owner_not_verified', f'Signed-in user is not a verified owner: {login_reason}')

    cat = load_catalog()
    if qid not in cat.q:
        raise QuestionError(404, 'unknown_question', f'Unknown catalog question: {qid}')
    refused = _tap_refusal_reason(cat, qid)
    if refused is not None:
        raise QuestionError(403, 'tap_not_allowed', refused)

    body = body if isinstance(body, dict) else {}
    booking_enabled = body.get('booking_enabled')
    q = cat.q[qid]
    choices = cat.choices(qid)
    if choices:
        raw_choice = body.get('choice') if body.get('choice') is not None else body.get('value')
        chosen = cat.as_choice(qid, raw_choice)
        if chosen is None:
            raise QuestionError(422, 'invalid_choice', f'Choice {raw_choice!r} is not in catalog for {qid}')
        val = str(chosen['id'])
        words = str(chosen.get('label') or val)
    else:
        raw_val = body.get('value')
        if not isinstance(raw_val, str) or not raw_val.strip():
            raise QuestionError(422, 'value_required', 'Send {"value": "<answer>"} for this question')
        if has_secret(raw_val):
            raise QuestionError(422, 'secret_refused', 'Refused: password, key, or bank detail')
        if _LINE_BREAK_RE.search(raw_val) or _CTRL_RE.search(raw_val):
            raise QuestionError(422, 'invalid_value', 'Answer must be a single plain line without line breaks')
        val = _one_line_plain(raw_val)
        if not val or len(val) > 300:
            raise QuestionError(422, 'invalid_value', 'Answer must be 1..300 plain characters')
        vtype = q.get('value_type')
        allow_vals = {str(x).strip().lower() for x in (q.get('allow_values') or ())}
        if vtype and val.lower() not in allow_vals:
            rx = VALUE_RX.get(vtype)
            if rx and not re.fullmatch(rx, val.strip()):
                raise QuestionError(422, 'invalid_value', f'Answer must be a valid {vtype}')
        words = val

    now_dt = now or datetime.now(timezone.utc)
    req_tap_id = str(body.get('tap_id') or body.get('message_id') or '').strip()
    if req_tap_id and (len(req_tap_id) > 128 or _LINE_BREAK_RE.search(req_tap_id) or _CTRL_RE.search(req_tap_id)):
        raise QuestionError(422, 'invalid_tap_id', 'tap_id must be a short plain identifier')

    replayed_fact = None
    commit_ver = 0
    with _feed_write_tx(store) as conn:
        _ensure_unique_ref_index(conn)
        require_enabled(store)
        facts = _all_facts(store, conn=conn, reconcile=False)
        events = _all_events(store, conn=conn)

        is_pending_now, _cur_db, cur_pub = _is_block_pending(
            store, conn, cat, facts, events, booking_enabled=booking_enabled
        )
        if is_pending_now and if_match:
            lc = _read_last_commit(conn, store.tenant)
            if (
                lc is not None
                and lc['op'] == 'tap'
                and lc['qid'] == qid
                and (not req_tap_id or lc['ref'] == req_tap_id)
                and lc['if_match'] == if_match.strip()
                and lc['db_version'] > cur_pub
                and _is_commit_publish_failed(store, lc)
            ):
                q_facts = [f for f in facts if f.get('qid') == qid]
                if q_facts and q_facts[-1].get('id') == lc['record_id'] and q_facts[-1].get('value') == val:
                    replayed_fact = q_facts[-1]

        if replayed_fact is None:
            cur = _settled_answer(facts, qid)
            expected_match = cur['id'] if cur else 'none'
            if not if_match or if_match.strip() != expected_match:
                raise QuestionError(409, 'if_match_conflict',
                                    f'If-Match must be {expected_match!r} (got {if_match!r})',
                                    expected=expected_match)
            tap_ref = req_tap_id or f'tap-{uuid.uuid4().hex[:12]}'
            if any(f.get('qid') == qid and f.get('ref') == tap_ref for f in facts):
                raise QuestionError(409, 'message_already_used', 'This tap id was already filed for this question')
            seq = _next_retract_seq(facts, now_dt)
            at = _iso(now_dt)
            row_data = {
                'qid': qid,
                'field': q.get('field', qid),
                'value': val,
                'value_norm': _norm(val),
                'status': 'answered',
                'proof': 'tap',
                'confidence': float(cat.ladder.get('owner_verbatim_own_channel', 0.95)),
                'words': words,
                'channel': 'web',
                'ref': tap_ref,
                'by_owner': True,
                'supersedes': cur['id'] if cur else '',
                'event_seq': seq,
                'event_at': at,
                'catalog_version': cat.version,
            }
            src = {
                'channel': 'web',
                'ref': tap_ref,
                'confidence': float(cat.ladder.get('owner_verbatim_own_channel', 0.95)),
                'words': words[:500],
            }
            try:
                rec = store.create('owner_fact', row_data, by=by, source=src, agent=False, route=True, conn=conn)
            except sqlite3.IntegrityError:
                raise QuestionError(409, 'message_already_used', 'This tap id was already filed for this question') from None
            new_db_ver = _bump_block_version(conn, store.tenant)
            commit_ver = new_db_ver
            _record_last_commit(
                conn,
                store.tenant,
                qid=qid,
                op='tap',
                ref=tap_ref,
                if_match=if_match.strip(),
                record_id=rec['id'],
                db_version=new_db_ver,
            )

    block_path, pending, pending_reason = _unpack_sync(
        _sync_owner_facts_block(store, cat, booking_enabled=booking_enabled, commit_ver=commit_ver)
    )
    out_block = str(block_path or (Path(store.path).parent / 'owner-facts-block.md'))
    fact_out = _public_fact(replayed_fact) if replayed_fact is not None else {'id': rec['id'], **_public_fact(rec['data'])}
    label = _one_line_plain(q.get('label') or q.get('field') or qid)
    out = {
        'status': 'stored',
        'fact': fact_out,
        'shown_back': f"Saved {label}: {_one_line_plain(fact_out['value'])} (in-app tap — you can undo this right away)",
        'undo': {
            'method': 'POST',
            'path': f'/api/biz/v1/questions/{qid}/retract',
            'if_match': fact_out['id'],
        },
        'current_fact_id': fact_out['id'],
        'owner_facts_block': out_block,
        **_text_mode_fields(store.tenant),
    }
    if replayed_fact is not None:
        out['replayed'] = True
    return _attach_block_status(out, pending, pending_reason)


def retract_fact(store, qid: str, body: dict | None, *, if_match: str | None, by: str, agent: bool = False,
                 now: datetime | None = None) -> dict:
    """Undo the current answered fact for `qid` by appending a `retracted` row inside one BEGIN IMMEDIATE transaction.
    If the undo uncovers an older answer, settle THAT answer against the transport record inside the SAME transaction
    (cascading to the next older answer if its read-back failed at the carrier; none left -> restore=None, open).
    DESIGN §7: Undo STILL WORKS while the feed is off (nothing is written to disk while off)."""
    cat = load_catalog()
    if qid not in cat.q:
        raise QuestionError(404, 'unknown_question', f'Unknown catalog question: {qid}')
    reason = _one_line_plain((body or {}).get('reason') or 'retracted')[:300] or 'retracted'
    now_dt = now or datetime.now(timezone.utc)

    replayed_row = None
    commit_ver = 0
    with store._tx() as conn:
        _ensure_unique_ref_index(conn)
        facts = _all_facts(store, conn=conn, reconcile=False)
        if off_reason(store) is None and if_match:
            events = _all_events(store, conn=conn)
            is_pending_now, _cur_db, cur_pub = _is_block_pending(store, conn, cat, facts, events)
            if is_pending_now:
                lc = _read_last_commit(conn, store.tenant)
                if (
                    lc is not None
                    and lc['op'] == 'retract'
                    and lc['qid'] == qid
                    and lc['if_match'] == if_match.strip()
                    and lc['db_version'] > cur_pub
                    and _is_commit_publish_failed(store, lc)
                ):
                    q_facts = [f for f in facts if f.get('qid') == qid]
                    matched_ret = next((f for f in q_facts if f.get('id') == lc['record_id']), None)
                    if matched_ret is not None:
                        ret_seq = int(matched_ret.get('event_seq') or 0)
                        if not any(int(f.get('event_seq') or 0) > ret_seq for f in q_facts):
                            replayed_row = matched_ret

        if replayed_row is not None:
            prev = _settled_answer(facts, qid)
        else:
            cur = _settled_answer(facts, qid)
            if cur is None or not if_match or if_match.strip() != cur['id']:
                raise QuestionError(409, 'if_match_conflict',
                                    f'If-Match must match current answer {cur["id"] if cur else "none"!r}')
            seq = _next_retract_seq(facts, now_dt)
            at = _iso(now_dt)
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
            rec = store.create('owner_fact', row_data, by=by, source=src, agent=agent, route=True, conn=conn)
            facts_after = _all_facts(store, conn=conn, reconcile=False)
            tx_transport, _ = _transport.load(store.tenant)
            failed_ids = tx_transport['failed_delivery_ids'] if tx_transport else frozenset()
            while failed_ids:
                cand_prev = _settled_answer(facts_after, qid)
                if not cand_prev or cand_prev.get('proof') != 'readback':
                    break
                prev_rb = str(cand_prev.get('readback_ref') or '').strip()
                if not prev_rb or prev_rb not in failed_ids:
                    break
                inv_seq = min(int(cand_prev.get('event_seq') or 0) + 1, seq - 1)
                inv_data = {
                    'qid': qid,
                    'field': cand_prev.get('field') or cat.q.get(qid, {}).get('field', qid),
                    'value': '',
                    'value_norm': '',
                    'status': 'needs-read-back',
                    'proof': '',
                    'confidence': 0.0,
                    'words': f'read-back {prev_rb} failed at carrier',
                    'channel': 'reconciler',
                    'ref': f"delivery_failed:{prev_rb}:{cand_prev['id']}",
                    'by_owner': False,
                    'invalidates': cand_prev['id'],
                    'readback_ref': prev_rb,
                    'event_seq': inv_seq,
                    'event_at': at,
                    'catalog_version': cat.version,
                }
                inv_src = {'channel': 'sms', 'ref': prev_rb, 'confidence': 1.0, 'words': 'read-back delivery failed'}
                try:
                    store.create('owner_fact', inv_data, by='system', source=inv_src, agent=False, route=True, conn=conn)
                except sqlite3.IntegrityError:
                    break
                facts_after = _all_facts(store, conn=conn, reconcile=False)
            new_db_ver = _bump_block_version(conn, store.tenant)
            commit_ver = new_db_ver
            _record_last_commit(
                conn,
                store.tenant,
                qid=qid,
                op='retract',
                ref=cur['id'],
                if_match=if_match.strip(),
                record_id=rec['id'],
                db_version=new_db_ver,
            )
            prev = _settled_answer(facts_after, qid)

    _bp, pending, pending_reason = _unpack_sync(_sync_owner_facts_block(store, cat, commit_ver=commit_ver))
    row_out = _public_fact(replayed_row) if replayed_row is not None else {'id': rec['id'], **_public_fact(rec['data'])}

    out = {
        'row': row_out,
        'restore': prev['value'] if prev else None,
        'current_fact_id': prev['id'] if prev else 'none',
    }
    if replayed_row is not None:
        out['replayed'] = True
    return _attach_block_status(out, pending, pending_reason)

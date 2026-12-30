"""Who the VERIFIED OWNER of this business is, and "is this sender that person?".

ONE place says it: the file /run/jambot-owner/owner.json, which the platform operator mounts read-only into this
business's app container. It holds one JSON object:

  {"tenant": "<this business's JAMBOT_TENANT>",
   "owners": [{"phones": ["+1 555 010 7777"], "logins": ["user_xxx"],
               "method": "code_by_text", "verified_at": "2026-01-02T15:04:00Z", "verified_by": "operator name"}]}

Not an env setting, on purpose: the app and the plugin installer write saved keys into the env files, and a key can be
made to read as a second setting. The path is fixed here, no part of it may be a link, and a file that is not on a
read-only mount is refused, so no data that the app, a user or an agent saves can name the owner. (Code that runs inside
the app process, such as a plugin, could change this module itself: nothing here protects against that.) The operator
mounts the FOLDER, not the single file: a file mounted alone keeps its old content when the host replaces it.

It FAILS CLOSED. Missing, unreadable in any part, or written for another business = NOT_CONFIGURED, which is never
yes. One bad entry refuses the whole record, so a typing mistake shows instead of half working.

This module changes nothing about the older login checks (BIZ_OWNER_USER_ID, BIZ_OWNER_CLERK_IDS); they do not read
this record and it does not read theirs.
"""
from __future__ import annotations

import json
import logging
import os
import re
import stat
from datetime import datetime, timezone
from enum import Enum

logger = logging.getLogger(__name__)

PATH = '/run/jambot-owner/owner.json'
# How the operator proved the number or login is the owner's.
METHODS = ('code_by_text', 'call_back', 'in_person')
MAX_RAW = 4000
PROOF_MAX_DAYS = 365  # host ruling 2026-12-24 mail 002: expired proof asks to re-verify, never silent no

_TOP_KEYS = {'tenant', 'owners'}
_OWNER_KEYS = {'phones', 'logins', 'method', 'verified_at', 'verified_by'}
_LOGIN_RE = re.compile(r'user_[A-Za-z0-9_]{3,80}')
_BY_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._@:+-]{1,79}')
_AT_RE = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?(Z|[+-]\d\d:\d\d)')


class Answer(str, Enum):
    """Only YES is true, so `if is_verified_owner(x):` cannot accept "no" or "not_configured"."""
    YES = 'yes'
    NO = 'no'
    NOT_CONFIGURED = 'not_configured'

    def __bool__(self):
        return self is Answer.YES


def normalise_phone(n) -> str:
    """The full number as +<country code><number>, or "" when it cannot be read.

    A plain ten digit number is a US one, and so is eleven digits starting with 1. +5550107777 keeps its own country
    code and is not +15550107777. Letters, an extension, an e-mail address or a list of numbers are unreadable, never
    "close enough". So are short codes (not a person's phone) and a country code starting with 0 (none exists).
    Running the result through again gives the same result.
    """
    if not isinstance(n, str):
        return ''
    t = n.strip()
    if not re.fullmatch(r'\+?[0-9 ().-]+', t):
        return ''
    d = re.sub(r'[^0-9]', '', t)
    if t.startswith('+'):
        if d.startswith('1'):
            return '+' + d if len(d) == 11 else ''
        return '+' + d if 8 <= len(d) <= 15 and d[0] != '0' else ''
    if len(d) == 10 and d[0] in '23456789':
        return '+1' + d
    return '+' + d if len(d) == 11 and d[0] == '1' else ''


class _Bad(ValueError):
    """Why the record is refused. The text never carries a value from the record."""


def _no_repeats(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise _Bad('a key is written twice')
    return out


def _strings(entry, key):
    value = entry.get(key, [])
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise _Bad(f'{key} is not a list of text')
    return value


def _owner(entry) -> dict:
    if not isinstance(entry, dict) or set(entry) - _OWNER_KEYS:
        raise _Bad('an owner entry is not an object with only the known keys')
    phones = set()
    for raw in _strings(entry, 'phones'):
        # Stored numbers name their country: no guessing in the record itself.
        number = normalise_phone(raw) if raw.strip().startswith('+') else ''
        if not number:
            raise _Bad('a phone is not a full number starting with +')
        phones.add(number)
    logins = set(_strings(entry, 'logins'))
    if not all(_LOGIN_RE.fullmatch(x) for x in logins):
        raise _Bad('a login is not a Clerk user id')
    if not phones and not logins:
        raise _Bad('an owner entry has no phone and no login')
    method, at, by = entry.get('method'), entry.get('verified_at'), entry.get('verified_by')
    if method not in METHODS:
        raise _Bad('method is not one of ' + ', '.join(METHODS))
    if not isinstance(at, str) or not _AT_RE.fullmatch(at):
        raise _Bad('verified_at is not a date and time with a time zone')
    try:
        datetime.fromisoformat(at.replace('Z', '+00:00'))
    except ValueError:
        raise _Bad('verified_at is not a real date and time') from None
    if not isinstance(by, str) or not _BY_RE.fullmatch(by):
        raise _Bad('verified_by is missing or not a plain name')
    return {'phones': frozenset(phones), 'logins': frozenset(logins), 'method': method, 'verified_at': at,
            'verified_by': by}


def _on_read_only_mount(fd) -> bool:
    return bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY)


def _read() -> str | None:
    """The record as text, None when the operator mounted none."""
    folder = os.path.dirname(PATH)
    if os.path.realpath(folder) != folder:
        raise _Bad('a folder of the path is a link')
    try:
        fd = os.open(PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise _Bad('the file cannot be opened') from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _Bad('it is not a file')
        if not _on_read_only_mount(fd):
            raise _Bad('the file is not on a read-only mount')
        data = os.read(fd, MAX_RAW + 1)
    except OSError:
        raise _Bad('the file cannot be read') from None
    finally:
        os.close(fd)
    if len(data) > MAX_RAW:
        raise _Bad('the record is too long')
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        raise _Bad('the record is not UTF-8') from None


def load() -> tuple[list | None, str]:
    """(owner entries, 'ok'), or (None, why not). Read per call. The reason carries no value from the record, so it
    is safe to log or show."""
    try:
        raw = _read()
        if raw is None:
            return None, 'there is no owner record'
        try:
            doc = json.loads(raw, object_pairs_hook=_no_repeats)
        except _Bad:
            raise
        except (ValueError, RecursionError):
            raise _Bad('the record is not JSON') from None
        if not isinstance(doc, dict) or set(doc) != _TOP_KEYS:
            raise _Bad('the record is not {tenant, owners}')
        tenant = (os.getenv('JAMBOT_TENANT') or '').strip()
        if not tenant or doc['tenant'] != tenant:
            raise _Bad('the record is not for this business (tenant differs from JAMBOT_TENANT)')
        if not isinstance(doc['owners'], list) or not doc['owners']:
            raise _Bad('owners is not a list with at least one entry')
        return [_owner(e) for e in doc['owners']], 'ok'
    except _Bad as exc:
        logger.error('The owner record is refused, so there is no verified owner: %s', exc)
        return None, str(exc)


def is_verified_owner(sender, *, kind: str = 'phone', session: str = '') -> Answer:
    """Is this sender the verified owner? YES, NO or NOT_CONFIGURED (also when the record names nothing of this kind).

    kind='phone': `sender` is the number AS THE CARRIER GAVE IT, starting with +. A number without its country code is
    NO: it may already have lost the +, and a foreign ten digit number would then read as a US one.

    kind='login': `sender` is g.biz_by ('clerk:user_...') and `session` is g.biz_session; anything but 'clerk' (staff,
    agent, missing) is NO. YES proves whose sign-in made the request, not that the person clicked: a page an agent wrote
    runs in the owner's browser with the same sign-in. Where a real yes from the owner is needed, use the phone.
    """
    if kind not in ('phone', 'login'):
        raise ValueError("kind is 'phone' or 'login'")
    owners, _why = load()
    if owners is None:
        return Answer.NOT_CONFIGURED
    known = frozenset().union(*(o[kind + 's'] for o in owners))
    if not known:
        return Answer.NOT_CONFIGURED
    if not isinstance(sender, str):
        return Answer.NO
    if kind == 'login':
        prefix, _, uid = sender.partition(':')
        return Answer.YES if session == 'clerk' and prefix == 'clerk' and uid in known else Answer.NO
    number = normalise_phone(sender) if sender.strip().startswith('+') else ''
    return Answer.YES if number and number in known else Answer.NO


def verify_phone_proof(sender, *, max_age_days: int = PROOF_MAX_DAYS, event_at: datetime | None = None,
                       now: datetime | None = None) -> tuple[str, str, datetime | None]:
    """Detailed phone verification for live owner confirmations (host 2026-12-24 mail 002 + pilot §2 item 4).

    Returns (status, reason, verified_at_dt) where status is one of:
      'yes'                    verified owner phone, proof fresh (< max_age_days), and event_at >= verified_at
      'proof_expired'          matched owner phone, but proof is >= max_age_days old (ask for proof again; never silent no)
      'predates_verification'  matched owner phone, but event_at is strictly earlier than verified_at
      'not_configured'         no valid owner record / no phones configured
      'no'                     sender is not a verified owner phone
    """
    owners, why = load()
    if owners is None:
        return 'not_configured', why, None
    if not any(o['phones'] for o in owners):
        return 'not_configured', 'the owner record names no phone numbers', None
    if not isinstance(sender, str):
        return 'no', 'sender is not a verified owner phone', None
    number = normalise_phone(sender) if sender.strip().startswith('+') else ''
    if not number:
        return 'no', 'sender phone must start with + and country code', None
    matching = [o for o in owners if number in o['phones']]
    if not matching:
        return 'no', 'sender is not a verified owner phone', None

    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    parsed: list[datetime] = []
    for o in matching:
        dt = datetime.fromisoformat(o['verified_at'].replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        parsed.append(dt)
    latest_v = max(parsed)
    if latest_v > now_dt:
        return 'not_configured', 'owner verified_at is in the future', None
    if (now_dt - latest_v).days >= max_age_days:
        return 'proof_expired', f'owner proof is older than {max_age_days} days: ask for owner proof again', latest_v
    if event_at is not None:
        ev_dt = event_at if event_at.tzinfo else event_at.replace(tzinfo=timezone.utc)
        if ev_dt < latest_v:
            return 'predates_verification', 'message predates owner verification: read it back again', latest_v
    return 'yes', 'ok', latest_v


def verify_login_proof(sender, *, session: str = '', max_age_days: int = PROOF_MAX_DAYS,
                       now: datetime | None = None) -> tuple[str, str, datetime | None]:
    """Detailed Clerk login verification for in-app owner taps (same 365-day expiry rule as phone proof).

    Returns (status, reason, verified_at_dt) where status is one of:
      'yes'            signed-in Clerk login matches verified owner record and proof is fresh (< max_age_days)
      'proof_expired'  matched owner login, but proof is >= max_age_days old (ask for proof again; never silent no)
      'not_configured' no valid owner record / no logins configured
      'no'             caller is not a verified owner Clerk session (agent, staff, local, or other user)
    """
    owners, why = load()
    if owners is None:
        return 'not_configured', why, None
    if not any(o['logins'] for o in owners):
        return 'not_configured', 'the owner record names no logins', None
    if session != 'clerk' or not isinstance(sender, str):
        return 'no', 'an owner Clerk sign-in is required', None
    prefix, _, uid = sender.partition(':')
    if prefix != 'clerk' or not uid:
        return 'no', 'an owner Clerk sign-in is required', None
    matching = [o for o in owners if uid in o['logins']]
    if not matching:
        return 'no', 'signed-in user is not a verified owner', None

    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    parsed: list[datetime] = []
    for o in matching:
        dt = datetime.fromisoformat(o['verified_at'].replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        parsed.append(dt)
    latest_v = max(parsed)
    if latest_v > now_dt:
        return 'not_configured', 'owner verified_at is in the future', None
    if (now_dt - latest_v).days >= max_age_days:
        return 'proof_expired', f'owner proof is older than {max_age_days} days: ask for owner proof again', latest_v
    if is_verified_owner(sender, kind='login', session=session) is not Answer.YES:
        return 'no', 'signed-in user is not a verified owner', None
    return 'yes', 'ok', latest_v

"""The money and date rules of one business, each written once.

Home, Finances, Payments and Quotes all read their figures from here (through the hub summary and
GET /api/biz/v1/money/balances), so the same number is the same everywhere.

Days are the business's own: its company record's time zone, else the viewer's browser zone, else UTC
(zone_report says which, so a page can say it too). A time is late when it has passed; a day with no time is late only after that day has ended.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

INV_OPEN = ('sent', 'partial', 'overdue')
INV_CANCELLED = ('void', 'voided', 'cancelled', 'canceled')     # 'void' is today's; the rest only older records
INV_MOVES = ('draft', 'sent', 'partial', 'overdue', 'paid')     # the only statuses a payment may change
# Where a record keeps its money, the schema's own field first. The page has the same lists (money.js).
AMOUNT_NAMES = ('amount', 'total', 'total_amount')              # a quote reads 'total' first
CENT_NAMES = ('amount_cents', 'total_cents')
_MONEY_TEXT = re.compile(r'^\s*(-)?\s*\$?\s*(-)?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*$')
# Old US zone names: not every machine's zone database still has them.
_ZONE_ALIASES = {'us/alaska': 'America/Anchorage', 'us/arizona': 'America/Phoenix', 'us/central': 'America/Chicago',
                 'us/east-indiana': 'America/Indiana/Indianapolis', 'us/eastern': 'America/New_York',
                 'us/hawaii': 'Pacific/Honolulu', 'us/michigan': 'America/Detroit',
                 'us/mountain': 'America/Denver', 'us/pacific': 'America/Los_Angeles'}
EST_OPEN = ('issued', 'sent')
# A quote's own "good until" day. valid_until is the core field; the others are what older data used.
EXPIRY_KEYS = ('valid_until', 'x_valid_until', 'expires_at', 'expiry_date')
_DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_HALF_CENT = 0.005


@lru_cache(maxsize=1)
def _zone_names():
    return {n.lower(): n for n in available_timezones()}


def zone(name):
    """A ZoneInfo for a zone name in any letter case, or None. Free text ("Eastern") and bare offsets
    ("+05:30") are not guessed at."""
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 64:
        return None
    key = name.strip().lower()
    known = _ZONE_ALIASES.get(key) or _zone_names().get(key)
    try:
        return ZoneInfo(known) if known else None
    except Exception:      # listed but unreadable on this machine
        return None


def _stored_zone(conn):
    row = conn.execute("SELECT json_extract(data, '$.timezone') FROM records WHERE collection = 'company' "
                       "AND archived_at IS NULL LIMIT 1").fetchone()
    return row[0] if row else None


def zone_for(conn, viewer=None):
    """The business's zone, else the viewer's, else UTC."""
    return zone(_stored_zone(conn)) or zone(viewer) or timezone.utc


def zone_report(conn, viewer=None):
    """What a page needs so it never judges a zone itself: the business's zone as the server reads it (or None),
    whether one was typed in at all, and which clock the days come from."""
    stored = _stored_zone(conn)
    business, device = zone(stored), zone(viewer)
    return {'business': str(business) if business else None,
            'set': bool(stored is not None and str(stored).strip()),
            'using': str(business or device or 'UTC'),
            'from': 'business' if business else 'device' if device else 'utc'}


def day_of(value, tz):
    """The calendar day of a stored value as the business sees it, or None.

    A day with no time is that day. A time with no offset is already local. A time with an offset is moved
    into the business's zone first."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    try:
        if _DAY_RE.match(s):
            return date.fromisoformat(s)
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return None
    return dt.date() if dt.tzinfo is None else dt.astimezone(tz).date()


def has_passed(value, now):
    """True when the moment is behind us. now must be aware, in the business's zone."""
    if not isinstance(value, str):
        return False
    s = value.strip()
    try:
        if _DAY_RE.match(s):
            return date.fromisoformat(s) < now.date()
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return False
    return (dt if dt.tzinfo else dt.replace(tzinfo=now.tzinfo)) < now


def money_of(value):
    """An amount as a number: a number, or money written as text ("1500", "1,500.00", "$1,500"). Else None."""
    if isinstance(value, str):
        m = _MONEY_TEXT.match(value)
        if not m or (m.group(1) and m.group(2)):
            return None
        value = float(m.group(3).replace(',', '')) * (-1 if m.group(1) or m.group(2) else 1)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return float(value) if abs(value) != float('inf') else None


def read_amount(data, kind):
    """The money on a record -> (amount, unreadable). (None, False) = nothing written there;
    (None, True) = something is written that cannot be read, which is "check", never 0."""
    names = ('total', 'total_amount', 'amount') if kind == 'estimate' else AMOUNT_NAMES
    for keys, scale in ((names, 1), (CENT_NAMES, 100)):
        for key in keys:
            value = data.get(key)
            if value is None or value == '':
                continue
            amount = money_of(value)
            return (None, True) if amount is None else (amount / scale, False)
    return None, False


def status_of(data):
    """A record's status as compared everywhere: older records carry capitals ("Cancelled")."""
    return str(data.get('status') or '').strip().lower()


def estimate_expired(data, today, tz):
    """A quote still marked issued/sent whose own "good until" day is over."""
    if status_of(data) not in EST_OPEN:
        return False
    for key in EXPIRY_KEYS:
        if data.get(key):
            day = day_of(data[key], tz)
            return bool(day and day < today)
    return False


def records(conn, collection):
    return [(rid, json.loads(data)) for rid, data in conn.execute(
        'SELECT id, data FROM records WHERE collection = ? AND archived_at IS NULL', (collection,))]


def invoice_balances(conn, now):
    """{invoice id: what is still owed on it}. now: aware, in the business's zone.

    owed = face value minus the payments recorded for that invoice. check=True (owed None) whenever that
    subtraction cannot be trusted: no readable amount, an unknown status, "part paid" with no payment on file
    for it, a payment on the same job that was not recorded against any invoice, or money taken back from an
    invoice that was marked paid by hand. `status` is what is stored (lower case); `shown` is what an owner should read:
    an invoice with nothing owed and no doubt is paid, whatever its stored status says.
    """
    linked, loose_jobs = {}, set()
    for _, p in records(conn, 'payment'):
        iid = p.get('invoice_id')
        if iid:
            linked.setdefault(iid, []).append(p)
        elif p.get('job_id'):
            loose_jobs.add(p['job_id'])
    out = {}
    today = now.date()
    for rid, d in records(conn, 'invoice'):
        status = status_of(d)
        face = read_amount(d, 'invoice')[0]
        pays = linked.get(rid, [])
        amounts = [read_amount(p, 'payment')[0] for p in pays]
        paid = round(sum(a for a in amounts if a is not None), 2)
        paid_days = sorted(x for x in (day_of(p.get('paid_at'), now.tzinfo) for p in pays) if x)
        cancelled = status in INV_CANCELLED
        kind = ('open' if status in INV_OPEN else 'closed' if cancelled or status == 'paid'
                else 'draft' if status == 'draft' else 'unknown')
        owed, check = None, False
        if kind == 'closed':
            owed = 0.0
            if status == 'paid' and any(a is not None and a < 0 for a in amounts) \
                    and (face is None or paid < face - _HALF_CENT):
                owed, check = None, True
        elif kind != 'draft':
            check = (kind == 'unknown' or face is None or face < 0 or None in amounts
                     or paid < -_HALF_CENT                     # more taken back than was ever paid
                     or (status == 'partial' and not pays)
                     or bool(d.get('job_id') and d['job_id'] in loose_jobs))
            if not check:
                owed = round(max(0.0, face - paid), 2)
        elif face is not None and face >= 0 and None not in amounts:
            owed = round(max(0.0, face - paid), 2)      # not sent yet: never in the totals below
        settled = owed == 0 and not check and (kind == 'open' or (kind == 'draft' and paid > 0))
        shown = 'void' if cancelled else 'paid' if settled else 'check' if status == 'paid' and check else status
        due = day_of(d.get('due_on'), now.tzinfo)
        unpaid = kind == 'open' and (check or owed > 0)
        out[rid] = {'status': status, 'shown': shown, 'amount': face, 'paid': paid, 'owed': owed, 'check': check,
                    'unpaid': unpaid, 'overdue': bool(unpaid and (status == 'overdue' or (due and due < today))),
                    'due_on': due.isoformat() if due else None,
                    'paid_on': paid_days[-1].isoformat() if paid_days else None}
    return out


def payment_question(conn, invoice_id):
    """Asked before a new payment is added to an invoice: (code, field that says "yes", sentence) or None."""
    if not isinstance(invoice_id, str) or not invoice_id:
        return None
    b = invoice_balances(conn, datetime.now(timezone.utc)).get(invoice_id)
    if b is None:
        return None
    if b['status'] in INV_CANCELLED:
        return 'invoice_cancelled', 'also_cancelled', 'This invoice was cancelled. Record a payment on it anyway?'
    if b['status'] == 'paid' or b['shown'] == 'paid':
        return 'already_paid', 'also_paid', 'This invoice is already paid. Record this payment as well?'
    return None


def invoice_totals(balances):
    """The dashboard figures over every invoice. A value is None when any balance needs a check."""
    rows = balances.values()
    review = sum(1 for b in rows if b['check'])
    unpaid = [b for b in rows if b['unpaid']]
    overdue = [b for b in unpaid if b['overdue']]
    return {
        'invoices_unpaid': len(unpaid),
        'invoices_unpaid_value': None if review else round(sum(b['owed'] for b in unpaid), 2),
        'invoices_overdue': len(overdue),
        'invoices_overdue_value': None if review else round(sum(b['owed'] for b in overdue), 2),
        'invoices_review': review,
    }


def balances_answer(store, *, viewer_zone=None, now=None):
    """GET /api/biz/v1/money/balances."""
    now = now or datetime.now(timezone.utc)
    with store._read() as conn:
        from services.biz import home
        home.require_owner(conn, store.tenant)
        tz = zone_for(conn, viewer_zone)
        balances = invoice_balances(conn, now.astimezone(tz))
    return {'today': now.astimezone(tz).date().isoformat(), 'timezone': str(tz),
            'totals': invoice_totals(balances), 'invoices': balances}


# ── a payment moves its invoice ─────────────────────────────────────────────
def paid_on_invoice(conn, invoice_id):
    """What the payments recorded for this invoice add up to, or None when one of them cannot be read."""
    amounts = [read_amount(json.loads(row[0]), 'payment')[0] for row in conn.execute(
        "SELECT data FROM records WHERE collection = 'payment' AND archived_at IS NULL "
        "AND json_extract(data, '$.invoice_id') = ?", (invoice_id,))]
    return None if None in amounts else round(sum(amounts), 2)


def settled_status(status, face, before, after):
    """The status an invoice should have once the payments recorded for it went from `before` to `after`.

    None = leave it. A status somebody set by hand is only taken back when the payments themselves had
    covered the invoice (or part of it) and no longer do."""
    status = status_of({'status': status})
    if face is None or face <= 0 or before is None or after is None or abs(after - before) < _HALF_CENT \
            or status not in INV_MOVES:
        return None
    if after >= face - _HALF_CENT:
        new = 'paid'
    elif status == 'paid':
        if before < face - _HALF_CENT:
            return None                       # marked paid by a person, not by these payments
        new = 'partial' if after > 0 else 'sent'
    elif status in ('draft', 'sent', 'overdue') and after > 0:
        new = 'partial'
    elif status == 'partial' and after <= 0:
        new = 'sent'
    else:
        return None
    return None if new == status else new

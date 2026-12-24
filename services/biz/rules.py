"""The money and date rules of one business, each written once.

Home, Finances, Payments and Quotes all read their figures from here (through the hub summary and
GET /api/biz/v1/money/balances), so the same number is the same everywhere.

Days are the business's own: its company record's time zone, else the viewer's browser zone, else UTC.
A time is late when it has passed; a day with no time is late only after that day has ended.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

INV_OPEN = ('sent', 'partial', 'overdue')
INV_CLOSED = ('paid', 'void')
EST_OPEN = ('issued', 'sent')
# A quote's own "good until" day. valid_until is the core field; the others are what older data used.
EXPIRY_KEYS = ('valid_until', 'x_valid_until', 'expires_at', 'expiry_date')
_DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_HALF_CENT = 0.005


def zone(name):
    """A ZoneInfo for an IANA name, or None. Free text ("Eastern") is not guessed at."""
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 64:
        return None
    try:
        return ZoneInfo(name.strip())
    except Exception:      # unknown name, a path, or a directory inside the zone database
        return None


def zone_for(conn, viewer=None):
    """The business's zone, else the viewer's, else UTC."""
    row = conn.execute("SELECT json_extract(data, '$.timezone') FROM records WHERE collection = 'company' "
                       "AND archived_at IS NULL LIMIT 1").fetchone()
    return zone(row[0] if row else None) or zone(viewer) or timezone.utc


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
    """A stored amount, or None. True/False and text are not amounts."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return None
    return float(value) if abs(value) != float('inf') else None


def estimate_expired(data, today, tz):
    """A quote still marked issued/sent whose own "good until" day is over."""
    if data.get('status') not in EST_OPEN:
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
    subtraction cannot be trusted: no usable amount, an unknown status, "part paid" with no payment on file
    for it, or a payment on the same job that was not recorded against any invoice.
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
        status = d.get('status') or ''
        face = money_of(d.get('amount'))
        pays = linked.get(rid, [])
        amounts = [money_of(p.get('amount')) for p in pays]
        paid = round(sum(a for a in amounts if a is not None), 2)
        paid_days = sorted(x for x in (day_of(p.get('paid_at'), now.tzinfo) for p in pays) if x)
        kind = ('open' if status in INV_OPEN else 'closed' if status in INV_CLOSED
                else 'draft' if status == 'draft' else 'unknown')
        owed, check = None, False
        if kind == 'closed':
            owed = 0.0
        elif kind != 'draft':
            check = (kind == 'unknown' or face is None or face < 0 or None in amounts
                     or (status == 'partial' and not pays)
                     or bool(d.get('job_id') and d['job_id'] in loose_jobs))
            if not check:
                owed = round(max(0.0, face - paid), 2)
        elif face is not None and face >= 0:
            owed = round(max(0.0, face - paid), 2)      # not sent yet: never in the totals below
        due = day_of(d.get('due_on'), now.tzinfo)
        unpaid = kind == 'open' and (check or owed > 0)
        out[rid] = {'status': status, 'amount': face, 'paid': paid, 'owed': owed, 'check': check,
                    'unpaid': unpaid, 'overdue': bool(unpaid and (status == 'overdue' or (due and due < today))),
                    'due_on': due.isoformat() if due else None,
                    'paid_on': paid_days[-1].isoformat() if paid_days else None}
    return out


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
    row = conn.execute("SELECT TOTAL(json_extract(data, '$.amount')) FROM records WHERE collection = 'payment' "
                       "AND archived_at IS NULL AND json_extract(data, '$.invoice_id') = ?", (invoice_id,)).fetchone()
    return round(row[0] or 0.0, 2)


def settled_status(status, face, before, after):
    """The status an invoice should have once the payments recorded for it went from `before` to `after`.

    None = leave it. A status somebody set by hand is only taken back when the payments themselves had
    covered the invoice (or part of it) and no longer do."""
    if face is None or face <= 0 or status == 'void' or abs(after - before) < _HALF_CENT:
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

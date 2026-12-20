"""Repeating social posts: the pure date maths (no store, no clock of its own, no hidden randomness).

A series repeats one APPROVED post. Time is cut into windows (a week, a calendar month, or an N-day range), and in each
window the post goes out ONCE, on a day chosen inside that window: at random (the SERVER picks it, the moment the
window opens, using the rng it is handed) or on a fixed day. Everything is computed in the business's own time zone, so
a window is the owner's week / month, and a daylight-saving change never moves the clock time they asked for.

    window_for(...)  -> (first_day, last_day), both inclusive, the window that holds a given local day
    pick_moment(...) -> the UTC moment to post in a window, or None when the window has no usable day left
"""
from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CADENCES = ('weekly', 'monthly', 'range')
PICKS = ('random', 'fixed')
MIN_RANGE_DAYS, MAX_RANGE_DAYS = 2, 366
_HHMM = None


def parse_hhmm(raw, default='09:00'):
    s = str(raw or default)
    try:
        h, m = s.split(':')
        t = time(int(h), int(m))
    except (ValueError, TypeError):
        return None
    return t


def zone(name):
    try:
        return ZoneInfo(str(name or 'UTC'))
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return None


def window_for(cadence, starts_on: date, window_days, d: date):
    """The (first, last) local days of the window holding day `d`. Weekly = 7-day windows counted from starts_on;
    range = N-day windows counted from starts_on; monthly = calendar months (the first one starts on starts_on)."""
    if cadence == 'monthly':
        first = d.replace(day=1)
        last = d.replace(day=calendar.monthrange(d.year, d.month)[1])
        if first <= starts_on <= last:
            first = starts_on
        return first, last
    n = 7 if cadence == 'weekly' else int(window_days or 0)
    if cadence not in CADENCES or n < 1:
        raise ValueError('bad cadence')
    k = (d - starts_on).days // n if d >= starts_on else 0
    first = starts_on + timedelta(days=k * n)
    return first, first + timedelta(days=n - 1)


def pick_moment(cadence, first: date, last: date, today: date, *, pick, day, time_from, time_to, tz, rng, ends_on=None):
    """The UTC moment for this window. Never earlier than `today` (a window is opened late, never in the past) and never
    after ends_on. `day` is, for a fixed pick: weekly = weekday 0 (Mon) to 6, monthly = day of month, range = day number
    inside the range (0 = its first day); a fixed day that already went by this window means this window is skipped (None).
    Time of day: a random minute between time_from and time_to (both 'HH:MM'; equal = exactly that time)."""
    lo = max(first, today)
    hi = min(last, ends_on) if ends_on else last
    if lo > hi:
        return None
    days = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
    if pick == 'fixed':
        want = _fixed_day(cadence, first, last, day)
        if want is None or want not in days:
            return None
        chosen = want
    else:
        chosen = days[rng.randrange(len(days))]
    t0, t1 = parse_hhmm(time_from) or time(9, 0), parse_hhmm(time_to) or parse_hhmm(time_from) or time(9, 0)
    m0, m1 = t0.hour * 60 + t0.minute, t1.hour * 60 + t1.minute
    if m1 < m0:
        m0, m1 = m1, m0
    minute = m0 if m0 == m1 else m0 + rng.randrange(m1 - m0 + 1)
    z = zone(tz) or timezone.utc
    local = datetime.combine(chosen, time(minute // 60, minute % 60), tzinfo=z)
    return local.astimezone(timezone.utc)


def _fixed_day(cadence, first: date, last: date, day):
    if day is None:
        return None
    n = (last - first).days + 1
    if cadence == 'weekly':                            # a weekday, 0 = Monday
        return next((first + timedelta(days=i) for i in range(n) if (first + timedelta(days=i)).weekday() == int(day)), None)
    if cadence == 'monthly':                           # day of the month, clamped to the month's length
        return last.replace(day=min(max(int(day), 1), last.day))
    i = int(day)                                       # range: day number inside the range, 0 = its first day
    return first + timedelta(days=i) if 0 <= i < n else None


def clamp_check(cadence, window_days):
    """Plain-words problem with the cadence settings, or None."""
    if cadence not in CADENCES:
        return 'cadence is weekly, monthly or range'
    if cadence == 'range' and not (MIN_RANGE_DAYS <= int(window_days or 0) <= MAX_RANGE_DAYS):
        return f'a range is {MIN_RANGE_DAYS} to {MAX_RANGE_DAYS} days'
    return None

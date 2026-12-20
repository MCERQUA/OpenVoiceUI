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


def _exists(chosen: date, minute: int, z):
    """The UTC moment for local day + minute-of-day, or None when the clocks skip that wall time (a spring gap).
    A wall time that happens twice (autumn) takes its first occurrence: still inside the asked-for window."""
    local = datetime.combine(chosen, time(minute // 60, minute % 60), tzinfo=z)
    back = local.astimezone(timezone.utc).astimezone(z)
    if (back.date(), back.hour, back.minute) != (chosen, minute // 60, minute % 60):
        return None
    return local.astimezone(timezone.utc)


def pick_moment(cadence, first: date, last: date, today: date, *, pick, day, time_from, time_to, tz, rng, ends_on=None,
                now=None):
    """The UTC moment for this window, or None when the window has no usable moment left.
    Never earlier than `now` (a window opened late never picks a time that already went by) and never after ends_on.
    `day` is, for a fixed pick: weekly = weekday 0 (Mon) to 6, monthly = day of month, range = day number inside the
    range (0 = its first day). Time of day: a random minute between time_from and time_to ('HH:MM'; equal = exactly
    that time). A wall time the clocks skip is never offered (it would land outside the asked-for times)."""
    z = zone(tz) or timezone.utc
    lo = max(first, today)
    hi = min(last, ends_on) if ends_on else last
    if lo > hi:
        return None
    days = [lo + timedelta(days=i) for i in range((hi - lo).days + 1)]
    if pick == 'fixed':
        want = _fixed_day(cadence, first, last, day)
        days = [want] if want in days else []
    t0, t1 = parse_hhmm(time_from) or time(9, 0), parse_hhmm(time_to) or parse_hhmm(time_from) or time(9, 0)
    m0, m1 = t0.hour * 60 + t0.minute, t1.hour * 60 + t1.minute
    if m1 < m0:
        m0, m1 = m1, m0
    now_utc = now.astimezone(timezone.utc) if now else None
    pool = list(days)
    while pool:                                          # a random day first; one with no usable minute is dropped
        d = pool.pop(rng.randrange(len(pool)))
        ok = [m for m in range(m0, m1 + 1)
              if (mm := _exists(d, m, z)) is not None and (now_utc is None or mm > now_utc)]
        if ok:
            return _exists(d, ok[rng.randrange(len(ok))], z)
    return None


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
    if cadence == 'range' and not (isinstance(window_days, int) and not isinstance(window_days, bool)
                                   and MIN_RANGE_DAYS <= window_days <= MAX_RANGE_DAYS):
        return f'a range is {MIN_RANGE_DAYS} to {MAX_RANGE_DAYS} days'
    return None


def day_check(cadence, window_days, day):
    """Plain-words problem with a FIXED day for this cadence, or None."""
    if day is None:
        return 'A fixed day needs the day'
    if not isinstance(day, int) or isinstance(day, bool):
        return 'the fixed day is a whole number'
    if cadence == 'weekly' and not 0 <= day <= 6:
        return 'for a weekly repeat the day is 0 (Monday) to 6 (Sunday)'
    if cadence == 'monthly' and not 1 <= day <= 31:
        return 'for a monthly repeat the day is 1 to 31'
    if cadence == 'range' and not (isinstance(window_days, int) and 0 <= day < window_days):
        return 'for a range the day is 0 to one less than the number of days'
    return None

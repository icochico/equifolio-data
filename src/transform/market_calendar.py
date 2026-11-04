"""US equity market holidays (NYSE/Nasdaq full closures), by rule.

The exchanges publish the same ten holidays every year: New Year's Day, Martin
Luther King Jr. Day, Washington's Birthday, Good Friday, Memorial Day,
Juneteenth (from 2022), Independence Day, Labor Day, Thanksgiving and
Christmas. A Saturday holiday is observed the Friday before, a Sunday one the
Monday after — except New Year's Day on a Saturday, which is not moved into
the old year. Unscheduled closures (a national day of mourning, a hurricane)
follow no rule and are not here. Pure.
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import cache


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    """Western Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    return date(year, month, (h + m - 7 * n + 114) % 31 + 1)


def _observed(d: date) -> date:
    """A Saturday holiday is kept the Friday before, a Sunday one the Monday after."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    return d + timedelta(days=1) if d.weekday() == 6 else d


@cache
def holidays(year: int) -> frozenset[date]:
    out = {
        _nth_weekday(year, 1, 0, 3),               # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),               # Washington's Birthday
        _easter(year) - timedelta(days=2),         # Good Friday
        _last_weekday(year, 5, 0),                 # Memorial Day
        _observed(date(year, 7, 4)),               # Independence Day
        _nth_weekday(year, 9, 0, 1),               # Labor Day
        _nth_weekday(year, 11, 3, 4),              # Thanksgiving
        _observed(date(year, 12, 25)),             # Christmas
    }
    new_year = date(year, 1, 1)
    if new_year.weekday() != 5:                    # a Saturday one is not observed
        out.add(_observed(new_year))
    if year >= 2022:
        out.add(_observed(date(year, 6, 19)))      # Juneteenth
    return frozenset(out)


def is_session(d: date) -> bool:
    """Whether the market is scheduled to be open on `d`."""
    return d.weekday() < 5 and d not in holidays(d.year)


def sessions_between(a: date, b: date) -> int:
    """Scheduled sessions in (a, b]."""
    return sum(1 for k in range(1, (b - a).days + 1) if is_session(a + timedelta(days=k)))

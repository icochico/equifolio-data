"""An expected EPS we own, computed from what the company has already filed.

Analyst consensus is a vendor's property — no filing contains it — so a
platform that means to redistribute its numbers cannot serve one. This is the
alternative that is ours to give away: a forecast built only from filed
history, so it carries the same licence as the filings themselves.

It is **not** a consensus and must never be labelled as one. It says what this
company's own recent results imply for the coming quarter, which is a different
claim, and a weaker one. Where the company has published its own guidance, that
is the better number and takes precedence (see ingest/earnings_release.py).

The method, and why:

* **Year-ago quarter plus the recent year-over-year drift.** Earnings are
  seasonal — a retailer's December quarter is not its March quarter — so the
  base is the same quarter a year earlier, not the last one. The drift is the
  average year-over-year change across the four quarters before it.
* **Changes in dollars, not percentages.** Percentage growth is meaningless
  across zero, and a large part of this universe loses money: a company going
  from -$0.10 to -$0.05 has not "grown -50%", and one crossing from -$0.01 to
  $0.01 would produce an infinite rate.
* **Point in time.** A quarter's expectation uses only quarters filed before it
  was reported. Anything else is hindsight dressed as a forecast, and would
  score our own accuracy against figures we could not have had.
"""
from __future__ import annotations

from dataclasses import dataclass



@dataclass(frozen=True)
class Quarter:
    """One filed quarter, newest first in the series this module is given."""

    period_end: str
    eps: float | None
    filed: str | None = None


def _date(iso: str):
    from datetime import date

    return date(int(iso[0:4]), int(iso[5:7]), int(iso[8:10]))


#: How far from exactly one year back a quarter may sit and still be "the same
#: quarter a year ago". A 52/53-week fiscal calendar drifts by days, and a
#: 53-week year by a whole week.
YEAR_TOLERANCE_DAYS = 45

#: A year-on-year change more than this many times the median change of its
#: window is a broken quarter, not drift (see `expected_for`).
OUTLIER_CHANGE = 10.0


def _year_before(period_end: str, by_end: dict[str, float]) -> float | None:
    """The EPS of the quarter a year before `period_end`, by date.

    By date and not by position: a company missing a quarter from our history
    would otherwise have the base silently taken from five quarters back, which
    compares a December quarter against a September one.
    """
    target = _date(period_end)
    best, best_gap = None, None
    for end, eps in by_end.items():
        gap = abs((target - _date(end)).days - 365)
        if gap <= YEAR_TOLERANCE_DAYS and (best_gap is None or gap < best_gap):
            best, best_gap = eps, gap
    return best


def expected_for(period_end: str, prior: list[Quarter]) -> float | None:
    """The expectation for `period_end`, from quarters that precede it.

    `None` when there is no year-ago quarter to stand on — the honest answer
    for a company with less than a year of filings.
    """
    by_end = {q.period_end: q.eps for q in prior if q.eps is not None}
    # A full year of quarters behind it, not only the one a year back. A
    # recent listing files its year-ago quarter as a comparative, struck on its
    # pre-IPO share count and often a one-off: Cerebras' June 2025 quarter is
    # $1.91 from a remeasurement gain, and on it alone the model expected
    # $2.15 of a quarter that came in at -$2.98.
    target = _date(period_end)
    if sum(1 for end in by_end if 0 < (target - _date(end)).days <= 365 + YEAR_TOLERANCE_DAYS) < 4:
        return None
    base = _year_before(period_end, by_end)
    if base is None:
        return None

    # The year-over-year change in each of the four most recent quarters that
    # has one. Fewer than the full four still informs a drift; none leaves the
    # seasonal base standing alone.
    recent = sorted(by_end, reverse=True)[:4]
    changes = [
        by_end[end] - prev
        for end in recent
        if (prev := _year_before(end, by_end)) is not None
    ]
    # One corrupt quarter must not carry the drift. Bloom Energy's Q3 2024 was
    # stored at -60 a share (a thousand-fold tagging slip of -0.06); its change
    # of +59.9 in the mean had the model expect $19.95 of a $0.23 quarter. With
    # three or more changes, one over ten times their median size is left out.
    if len(changes) >= 3:
        sizes = sorted(abs(c) for c in changes)
        mid = len(sizes) // 2
        median = sizes[mid] if len(sizes) % 2 else (sizes[mid - 1] + sizes[mid]) / 2
        # Floored at a cent: a shell filing -0.01 every quarter has a median
        # change of zero, and one slipped -10 among them is still an outlier.
        floor = max(median, 0.01)
        changes = [c for c in changes if abs(c) <= OUTLIER_CHANGE * floor]
    if not changes:
        return round(base, 4)
    return round(base + sum(changes) / len(changes), 4)


def expectations(quarters: list[Quarter]) -> dict[str, float]:
    """{period_end: expected EPS} for every quarter that can have one.

    Each is computed from the quarters filed strictly before that one was —
    the same view a reader would have had the day before the results.
    """
    series = sorted(quarters, key=lambda q: q.period_end)
    out: dict[str, float] = {}
    for i, q in enumerate(series):
        prior = [p for p in series[:i] if p.eps is not None]
        # A quarter restated later must not inform an expectation that predates
        # the restatement; `filed` is what decides, when it is known.
        if q.filed:
            prior = [p for p in prior if not p.filed or p.filed <= q.filed]
        value = expected_for(q.period_end, prior)
        if value is not None:
            out[q.period_end] = value
    return out

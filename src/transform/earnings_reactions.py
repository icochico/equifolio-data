"""How a stock traded after its earnings reports.

For each release: the close before the market could react, then the close 1,
5 and 21 trading days later, against SPY over the same days. Every price is an
IEX close (redistributable with attribution), so the result may be shown to
customers; the trading calendar is SPY's IEX dates.

**The base close** is the last one before the news: an after-hours (`amc`)
release is priced into the next session, so its base is the release day's
close; a pre-market (`bmo`) or intraday (`dmh`) one moves the release day
itself, so its base is the close before.

**Splits.** IEX closes are as traded, so a 10-for-1 split reads as -90%.
`corporate_actions` records splits from the next periodic filing, up to a
quarter late and dated at the tag's effective date rather than the ex-date,
so it cannot be the trigger. The trigger is the price: an overnight move of a
split's size. A jump matched by a recorded split of that ratio (within
SPLIT_WINDOW_DAYS of it, its ratio within SPLIT_MATCH_TOL) is taken out of the return; one no filing explains
yet nulls that horizon and every later one, rather than guess.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import date

from src.transform.market_calendar import sessions_between

HORIZONS = (1, 5, 21)
#: A horizon may use the symbol's last close up to this many trading days old.
MAX_STALE_DAYS = 3
#: How far a recorded split's date may sit from the jump it explains.
SPLIT_WINDOW_DAYS = 30
#: An overnight move this large either way is the size of a split.
SPLIT_SIZED = 1.7
#: How far an overnight ratio may sit from a recorded split's and still be
#: that split: the ex-day carries the day's own move as well.
SPLIT_MATCH_TOL = 0.25
#: Scheduled sessions a horizon may lack from the calendar and still be read
#: as the market's own closures: an unscheduled one (a national day of
#: mourning) is in no holiday rule. More means IEX is missing sessions (a
#: backfill under way, a failed day), and counting on regardless would stretch
#: "a week after" into two. Holidays themselves are counted from the
#: exchange's rules (`market_calendar`): a fixed allowance of two in a month
#: marked every December release a gap, its 21 sessions spanning Christmas,
#: New Year and Martin Luther King Day — Micron's +62% month went missing.
UNSCHEDULED_ALLOWED = 1

Bar = tuple[date, float]
RELEASE_KEYS = ("period_end", "fiscal_period", "release_date", "session", "form")

#: A 6-K filed more than this long after its newest quarter is a late
#: comparative or restatement, not the day the results came out.
SIX_K_MAX_LAG_DAYS = 120
#: Filed releases and 6-K dates closer than this are the same quarter: a
#: 52/53-week quarter ends a few days off the calendar month end.
SAME_QUARTER_DAYS = 20


def base_date(release_date: date, session: str, calendar: list[date]) -> date | None:
    """The trading date whose close the reaction is measured from."""
    after_close = session == "amc"
    i = bisect_right(calendar, release_date) if after_close else bisect_left(calendar, release_date)
    return calendar[i - 1] if i > 0 else None


def split_jump(prev: float, close: float) -> float | None:
    """The overnight ratio prev/close when it is the size of a split (1.7x or
    more either way), else None. Deliberately wide: a split's ex-day carries
    the day's own move too (a 1-for-5 that also fell 10% is 4.5x, not 5x), so
    a snap to the exact ratio lets ordinary splits through as +350%. A real
    fall of 41% or more overnight also qualifies, and is nulled unless a filing
    explains it: a missing figure, never a wrong one."""
    if prev <= 0 or close <= 0:
        return None
    r = prev / close
    return r if r >= SPLIT_SIZED or r <= 1 / SPLIT_SIZED else None


def _close_at(closes: list[Bar], dates: list[date], calendar: list[date], ci: int) -> float | None:
    """The symbol's close on calendar[ci], else its last within
    MAX_STALE_DAYS trading days."""
    j = bisect_right(dates, calendar[ci]) - 1
    if j < 0:
        return None
    floor = calendar[max(0, ci - MAX_STALE_DAYS)]
    return closes[j][1] if dates[j] >= floor else None


def measure(release: dict, closes: list[Bar], spy: list[Bar],
            splits: list[tuple[date, float]]) -> dict:
    """One release's reaction, in the shape `/v1/earnings-reactions` serves."""
    calendar = [d for d, _ in spy]
    dates = [d for d, _ in closes]
    out = {k: release[k] for k in RELEASE_KEYS}
    none = {str(h): None for h in HORIZONS}
    b = base_date(release["release_date"], release["session"], calendar)
    bi = calendar.index(b) if b is not None else None
    base = _close_at(closes, dates, calendar, bi) if bi is not None else None
    if base is None:
        return {**out, "base_date": b, "base_close": None, "moves": dict(none), "spy": dict(none),
                "split_factor": 1.0, "note": "no_price"}

    # Overnight jumps of a split's size after the base, each either explained
    # by a recorded split (its ratio) or not (None).
    last = calendar[min(len(calendar) - 1, bi + max(HORIZONS))]
    jumps: list[tuple[date, float | None]] = []
    for (_, p0), (d1, p1) in zip(closes, closes[1:], strict=False):
        if d1 <= b or d1 > last:
            continue
        k = split_jump(p0, p1)
        if k is None:
            continue
        near = [a for dt, a in splits
                if abs((dt - d1).days) <= SPLIT_WINDOW_DAYS and abs(k / a - 1) <= SPLIT_MATCH_TOL]
        jumps.append((d1, near[0] if near else None))

    moves, spy_moves, factor, note = {}, {}, 1.0, None
    for h in HORIZONS:
        key, ci = str(h), bi + h
        if ci >= len(calendar):
            moves[key] = spy_moves[key] = None
            continue
        dn = calendar[ci]
        if sessions_between(b, dn) - h > UNSCHEDULED_ALLOWED:
            moves[key] = spy_moves[key] = None
            note = note or "gap"
            continue
        crossed = [a for d, a in jumps if d <= dn]
        if any(a is None for a in crossed):
            moves[key], note = None, "split"
        else:
            f = 1.0
            for a in crossed:
                f *= a
            px = _close_at(closes, dates, calendar, ci)
            moves[key] = round(px * f / base - 1, 4) if px is not None else None
            factor = f
        spy_moves[key] = round(spy[ci][1] / spy[bi][1] - 1, 4)
    return {**out, "base_date": b, "base_close": base, "moves": moves, "spy": spy_moves,
            "split_factor": factor, "note": note}


def average(reactions: list[dict]) -> dict[str, dict | None]:
    """Per horizon: the mean move, how many it is over, how many were up, and
    SPY's mean over the same releases; None under two moves."""
    out: dict[str, dict | None] = {}
    for h in HORIZONS:
        key = str(h)
        pairs = [(r["moves"][key], r["spy"][key]) for r in reactions if r["moves"][key] is not None]
        if len(pairs) < 2:
            out[key] = None
            continue
        spys = [s for _, s in pairs if s is not None]
        out[key] = {"mean": round(sum(m for m, _ in pairs) / len(pairs), 4), "n": len(pairs),
                    "up": sum(1 for m, _ in pairs if m > 0),
                    "spy": round(sum(spys) / len(spys), 4) if spys else None}
    return out



def six_k_releases(rows: list[tuple[date, str, date]]) -> list[dict]:
    """A foreign filer's releases from the quarters its 6-Ks report.

    `rows` are (period_end, fp, first filed). A results 6-K repeats the
    year-ago quarter, so each filing date goes to the newest quarter filed
    that day only. A 6-K carries no time of day; foreign companies mostly
    publish before the US open, so the session is bmo. Newest first."""
    newest: dict[date, tuple[date, str]] = {}
    for pe, fp, filed in rows:
        if filed not in newest or pe > newest[filed][0]:
            newest[filed] = (pe, fp)
    out = [{"period_end": pe, "fiscal_period": "FY" if fp == "Q4" else "Q",
            "release_date": filed, "session": "bmo", "form": "6-K"}
           for filed, (pe, fp) in newest.items()
           if 0 <= (filed - pe).days <= SIX_K_MAX_LAG_DAYS]
    return sorted(out, key=lambda r: r["period_end"], reverse=True)


def merge_releases(filed: list[dict], six_k: list[dict], limit: int) -> list[dict]:
    """Filed releases plus the 6-K quarters they do not cover, newest `limit`."""
    extra = [r for r in six_k if all(abs((r["period_end"] - f["period_end"]).days)
                                     > SAME_QUARTER_DAYS for f in filed)]
    return sorted(filed + extra, key=lambda r: r["period_end"], reverse=True)[:limit]

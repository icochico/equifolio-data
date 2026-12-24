"""Stock splits, from the filings that declare them.

A split does not change what a company earned, but it changes the number the
company reports it over. ServiceNow's quarter to September 2025 was filed as
$2.40 of EPS on 209.5m diluted shares; after its 5-for-1 split in December
2025, the same company reports $0.29 on 1,034m. Charting the two side by side
draws a collapse in earnings that never happened.

Filings restate their own comparatives, so the history heals itself a year
later when each quarter reappears as the prior-year column of the next one.
Until then the only thing that puts the series on one basis is the split ratio,
and that is filed too: `StockholdersEquityNoteStockSplitConversionRatio1`, a
standard us-gaap tag, carries 5 for ServiceNow against 2025-12-05.

**Nothing is written on the strength of the tag alone.** The tag says what the
ratio was; the filed share counts say what actually happened to the
denominator, and only a ratio the two agree on is recorded. A filer tagging a
1-for-10 reverse split as "10" rather than "0.1" would otherwise have its
history adjusted the wrong way — a tenfold error dressed as a correction. Where
they disagree, the split is skipped and counted, not guessed.

CLI:  python -m src.ingest.splits NOW AAPL
"""
from __future__ import annotations

import math
from pathlib import Path

SILVER_COLUMNS = ("symbol", "dt", "kind", "amount", "ingested_at")

#: us-gaap tags carrying a split ratio. The unsuffixed form is the older one;
#: filers use either.
SPLIT_TAGS = (
    "StockholdersEquityNoteStockSplitConversionRatio1",
    "StockholdersEquityNoteStockSplitConversionRatio",
)

#: Share-count tags whose movement corroborates a ratio.
_SHARE_TAGS = (
    "WeightedAverageNumberOfDilutedSharesOutstanding",
    "WeightedAverageNumberOfSharesOutstandingBasic",
    "CommonStockSharesOutstanding",
)

#: How far the filed share counts may sit from the tagged ratio and still be
#: taken to confirm it. Wide, because the counts either side of a split are
#: measured at different dates and the company issues and buys back shares in
#: between; narrow enough that 5 can never be confirmed by a 1-for-10.
_TOLERANCE = 0.25

#: A ratio outside this range is a tagging error, not a split.
_MIN_RATIO, _MAX_RATIO = 0.01, 100.0


def _points(cf: dict, tag: str) -> list[dict]:
    node = (cf.get("facts") or {}).get("us-gaap", {}).get(tag)
    if not node:
        return []
    return [p for unit in (node.get("units") or {}).values() for p in unit]


#: One split is often tagged against several dates — announcement, record and
#: effective — and Nvidia's 2021 4-for-1 appears against both 3 June and 19
#: July. Compounding those would adjust everything before them by sixteen.
#: Declarations of the same ratio within this window are one event.
SAME_EVENT_DAYS = 180


#: Two confirmed splits this close with nearly one ratio are one split. Nuwellis'
#: 1-for-35 is tagged 0.028 on 26 June 2024 and 0.029 on the 27th, and
#: Rockwell Medical's 1-for-11 as both 0.1 and 0.09 on one day.
ONE_SPLIT_DAYS = 60

#: How far either side of a split the share counts compared are filed.
SHARE_WINDOW_DAYS = 400


def _days(a: str, b: str) -> int:
    from datetime import date

    d = [date(int(x[0:4]), int(x[5:7]), int(x[8:10])) for x in (a, b)]
    return abs((d[0] - d[1]).days)


def declared_splits(cf: dict) -> list[tuple[str, float]]:
    """(effective date, ratio) for every split a companyfacts document declares.

    The ratio is "shares after, per share before": 5 for a 5-for-1. Dates are
    the tag's own `end`, which is the date the split applied. Repeat
    declarations of one event are collapsed to its latest date, which is the
    one the new share count actually starts from.
    """
    points = [p for tag in SPLIT_TAGS for p in _points(cf, tag)
              if p.get("end") and isinstance(p.get("val"), (int, float))
              and _MIN_RATIO <= float(p["val"]) <= _MAX_RATIO and float(p["val"]) != 1.0]
    # An instant is the effective date; a duration only repeats the ratio
    # against a period end. Energous' 1-for-30 of 7 August 2025 is also tagged
    # against the year to 31 December, and collapsed to that date the share
    # counts either side of it were all on the new basis. Durations date a
    # split only for a filer that never tags the instant.
    instants = [p for p in points if not p.get("start")]

    def restates_an_instant(p: dict) -> bool:
        # A duration repeating a split an instant already dates: it covers the
        # instant or begins within a year after it (the next year's notes).
        return any(_same_ratio(float(i["val"]), float(p["val"]))
                   and p["start"] <= i["end"] <= p["end"]
                   or (_same_ratio(float(i["val"]), float(p["val"])) and i["end"] < p["start"]
                       and _days(i["end"], p["start"]) <= SHARE_WINDOW_DAYS)
                   for i in instants)
    dated = instants + [p for p in points if p.get("start") and not restates_an_instant(p)]
    # Every ratio a date was declared with, in filing order: Energous tagged its
    # 1-for-20 as 20 in some filings and 0.05 in others. The counts decide
    # (`corroborated`); nothing here picks one.
    found: dict[str, list[float]] = {}
    for p in sorted(dated, key=lambda p: p.get("filed") or ""):
        ratios = found.setdefault(p["end"], [])
        if not any(_same_ratio(r, float(p["val"])) for r in ratios):
            ratios.append(float(p["val"]))

    out: list[tuple[str, float]] = []
    for end in sorted(found):
        for ratio in found[end]:
            same = [k for k, (d, r) in enumerate(out)
                    if _same_ratio(r, ratio) and _days(d, end) <= SAME_EVENT_DAYS]
            if same:
                out[same[-1]] = (end, out[same[-1]][1])  # same event, later date
            else:
                out.append((end, ratio))
    return out


def _same_ratio(a: float, b: float) -> bool:
    """One ratio rounded two ways: Aviat's 1-for-12 is tagged 0.0833 and
    0.083333 on the same date, and two splits would adjust it 144-fold."""
    return abs(a - b) <= 0.02 * max(abs(a), abs(b))


def share_ratio(cf: dict, date: str) -> float | None:
    """How the filed share count actually moved across `date`.

    The median count reported for periods ending after the date over the median
    reported before it. Medians rather than the nearest two figures, because a
    single quarter's count can move on an issuance and one outlier either side
    would speak louder than the split.
    """
    before: list[float] = []
    after: list[float] = []
    for tag in _SHARE_TAGS:
        for p in _points(cf, tag):
            end, val = p.get("end"), p.get("val")
            if not end or not isinstance(val, (int, float)) or val <= 0:
                continue
            # Only figures filed after the split can be on the new basis, so a
            # pre-split period restated later lands in `after` — which is what
            # the comparison needs: the basis, not the period.
            filed = p.get("filed") or ""
            # And only figures filed near the split. A company that has split
            # before has a third basis further back: NVIDIA's counts from
            # before its 2021 4-for-1 pulled the "before" median of its 2024
            # 10-for-1 down to 608m, the observed ratio came out at 40, and the
            # split was refused — leaving every pre-2024 per-share figure ten
            # times too large.
            if not filed or _days(filed, date) > SHARE_WINDOW_DAYS:
                continue
            (after if filed >= date else before).append(float(val))
    if not before or not after:
        return None

    def median(xs: list[float]) -> float:
        s = sorted(xs)
        mid = len(s) // 2
        return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2

    b = median(before)
    return median(after) / b if b else None


def restated_ratio(cf: dict, date: str) -> float | None:
    """The same period's share count as restated after `date` over as first filed
    before it: the split itself, whatever the company issued around it.

    Filings restate their comparatives onto the new basis, so a quarter filed
    before the split and again a year later in the next 10-Q's prior-year
    column moved by exactly the ratio. Energous tripled its share count around
    its 1-for-30, and counts either side of the date (`share_ratio`) could not
    say so; its June 2025 quarter, 35.6m as filed and 1.19m restated, could.
    """
    periods: dict[tuple, tuple[list[float], list[tuple[str, float]]]] = {}
    for tag in _SHARE_TAGS:
        for p in _points(cf, tag):
            end, val, filed = p.get("end"), p.get("val"), p.get("filed") or ""
            if not end or end > date or not filed or not isinstance(val, (int, float)) \
                    or val <= 0 or _days(filed, date) > SHARE_WINDOW_DAYS:
                continue
            before, after = periods.setdefault((tag, p.get("start"), end), ([], []))
            if filed >= date:
                after.append((filed, float(val)))
            else:
                before.append(float(val))

    def median(xs: list[float]) -> float:
        s = sorted(xs)
        mid = len(s) // 2
        return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2

    ratios = []
    for before, after in periods.values():
        if not before or not after:
            continue
        # The latest restatement speaks for the period: ICE's first 10-Q after
        # its 5-for-1 still carried 2015 on the old basis, its next 10-K did not.
        last = max(f for f, _ in after)
        ratio = median([v for f, v in after if f == last]) / median(before)
        # Only a period that moved is evidence. One not yet restated says
        # nothing about the ratio, and if none moved the counts either side
        # decide (`share_ratio`).
        if abs(ratio - 1) > _TOLERANCE:
            ratios.append(ratio)
    return median(ratios) if ratios else None


def _counts_by_filing(cf: dict) -> list[dict[str, float]]:
    """Each share count the company filed, as {filing date: value}."""
    counts: dict[tuple, dict[str, float]] = {}
    for tag in _SHARE_TAGS:
        for p in _points(cf, tag):
            if (p.get("end") and p.get("filed") and isinstance(p.get("val"), (int, float))
                    and p["val"] > 0):
                key = (tag, p.get("start"), p["end"])
                counts.setdefault(key, {})[p["filed"]] = float(p["val"])
    return list(counts.values())


def _moved_once(cf: dict, first: str, last: str, ratio: float) -> bool:
    """Whether the counts filed before `first` and again from `last` on moved by
    `ratio` once rather than twice. False when none was filed on both sides."""
    moves = []
    for by_filing in _counts_by_filing(cf):
        old = [f for f in by_filing if f < first and _days(f, first) <= SHARE_WINDOW_DAYS]
        new = [f for f in by_filing if f >= last and _days(f, last) <= SHARE_WINDOW_DAYS]
        if old and new:
            moves.append(math.log(by_filing[min(new)] / by_filing[max(old)]))
    if not moves:
        return False
    moved, step = sorted(moves)[len(moves) // 2], math.log(ratio)
    return abs(moved - step) < abs(moved - 2 * step)


def _each_once(cf: dict, confirmed: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """`confirmed` without one split recorded at two dates months apart.

    Forum Energy's 1-for-20 is tagged on the day it was approved, 12 May 2020,
    and the day it was made, 9 November. Both are confirmed, by the same move.
    The later date stands, unless a filing had restated before it."""
    out: list[tuple[str, float]] = []
    for date, ratio in confirmed:
        if out and abs(out[-1][1] - ratio) <= 0.15 * max(out[-1][1], ratio):
            first = out[-1][0]
            if _days(first, date) <= SHARE_WINDOW_DAYS and _moved_once(cf, first, date, ratio):
                restated = _first_restated(cf, date, ratio) or date
                out[-1] = (max(first, min(date, restated)), out[-1][1])
                continue
        out.append((date, ratio))
    return out


def _first_restated(cf: dict, date: str, ratio: float) -> str | None:
    """When the first filing came that gives most of the share counts it repeats
    from earlier filings multiplied by `ratio`, within a year or so of `date`.

    A split tagged only against periods is dated by the last of them, and every
    figure filed on the new basis since then would be adjusted again."""
    if abs(ratio - 1) <= 0.2:
        return None  # "restated" and "repeated" look the same
    votes: dict[str, list[bool]] = {}
    for by_filing in _counts_by_filing(cf):
        filed = sorted(by_filing)
        for old, new in zip(filed, filed[1:], strict=False):
            if _days(new, date) <= SHARE_WINDOW_DAYS:
                votes.setdefault(new, []).append(abs(by_filing[new] / by_filing[old] / ratio - 1) <= 0.1)
    return min((f for f, moved in votes.items() if sum(moved) * 2 > len(moved)), default=None)


def corroborated(cf: dict) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """(confirmed, rejected) splits — those the filed share counts agree with:
    a restated period where there is one, else the counts either side."""
    confirmed, rejected = [], []
    # Days, not reporting periods. Tonix's second 1-for-10 of 2019 is tagged 29
    # October to 1 November; a filing that restated by ten in March did so for
    # the split before.
    instants = {p["end"] for tag in SPLIT_TAGS for p in _points(cf, tag)
                if p.get("end") and (not p.get("start") or _days(p["start"], p["end"]) <= 31)}
    for date, ratio in declared_splits(cf):
        observed = restated_ratio(cf, date)
        if observed is None:
            observed = share_ratio(cf, date)
        if observed is None or ratio <= 0:
            rejected.append((date, ratio))
            continue
        # Compared as a proportion, so a 5 confirmed by a 4.6 passes and a 5
        # "confirmed" by a 0.2 does not.
        off = abs(observed - ratio) / ratio
        # And nearer the ratio than no split at all: counts that never moved are
        # within a quarter of any ratio from 0.8 to 1.33.
        if off <= _TOLERANCE and abs(math.log(observed / ratio)) < abs(math.log(observed)):
            if date not in instants:
                date = _first_restated(cf, date, ratio) or date
            date = effective_date(cf, date, ratio)
            # One split rounded two ways, or tagged against several periods and
            # restated by one filing (Nektar's 1-for-15 of June 2025, in the
            # notes of three): recorded once, at the ratio nearer the counts.
            twin = next((k for k, (d, r) in enumerate(confirmed)
                         if _days(d, date) <= ONE_SPLIT_DAYS and abs(r - ratio) <= 0.15 * max(r, ratio)), None)
            if twin is None:
                confirmed.append((date, ratio))
            elif abs(math.log(observed / ratio)) < abs(math.log(observed / confirmed[twin][1])):
                confirmed[twin] = (confirmed[twin][0], ratio)
        else:
            rejected.append((date, ratio))
    return _each_once(cf, sorted(confirmed)), rejected


#: How long after its tagged date a cover still on the old basis can move a
#: split: approval to distribution is weeks (Monster 3, Cintas about 18).
EFFECTIVE_WITHIN_DAYS = 120


def effective_date(cf: dict, date: str, ratio: float) -> str:
    """`date`, or the day after the last filing that proves the split had not
    yet happened: its own cover count, dated on or after `date`, still on the
    old basis.

    A split can be tagged against the day the board approved it. Monster's
    2-for-1 of 2026 is tagged 8 July, but its 10-Q of 7 August counts 979.5m
    shares on its cover at 31 July, as before; only November's counts 1,957.5m.
    Dated 8 July, that August 10-Q read as filed after the split on the old
    basis, and its share counts were doubled. A cover dated before `date`
    (CrowdStrike filed the day after its split, its cover a week earlier) says
    nothing either way.
    """
    from datetime import date as day
    from datetime import timedelta

    node = (cf.get("facts") or {}).get("dei", {}).get("EntityCommonStockSharesOutstanding") or {}
    covers: dict[str, list] = {}  # filing -> [filed, latest end, total]; classes are summed
    for p in (node.get("units") or {}).get("shares", []):
        end, val, filed = p.get("end"), p.get("val"), p.get("filed")
        if not end or not filed or not isinstance(val, (int, float)) or val <= 0:
            continue
        c = covers.setdefault(p.get("accn") or filed, [filed, end, 0.0])
        if end > c[1]:
            c[1], c[2] = end, 0.0
        if end == c[1]:
            c[2] += float(val)
    # The old basis: the last cover filed before `date`. One dated before it
    # but filed after can already be restated: Netflix's 10-Q of 17 July 2015
    # gave 426m shares at 30 June, after its 7-for-1 of 14 July.
    before = [c for c in covers.values() if c[0] < date]
    # Forward splits of at least 3-for-2 only. A reverse split is mostly
    # effective on its tagged date, and the filers that make one issue heavily:
    # QXO's 1-for-8 came with $4bn of new stock, and its cover counts say
    # nothing about the basis. Under 1.5 (BorgWarner's 1.13, a spin-off
    # adjustment) the counts cannot tell the bases apart.
    if not before or ratio < 1.5:
        return date
    base = max(before, key=lambda c: c[0])[2]
    last_old, first_new = "", ""
    for filed, end, total in covers.values():
        if end < date:
            continue
        # Nearer the old count than the old count times the ratio, on a log
        # scale: no split yet. Only a cover soon after `date` can say so.
        moved = math.log(total / base)
        if abs(moved) < abs(moved - math.log(ratio)):
            if _days(date, end) <= EFFECTIVE_WITHIN_DAYS and filed > last_old:
                last_old = filed
        elif _days(date, end) <= SHARE_WINDOW_DAYS and (not first_new or filed < first_new):
            # Near the split: Old Dominion's covers after its 2024 2-for-1 sit
            # on yet another basis.
            first_new = filed
    # And a later cover must show the new count. Old Dominion's 3-for-2 of
    # March 2020 is tagged against 31 December, its covers either side all
    # already split: without a cover on the new basis, the old one is no proof.
    if not last_old or not first_new or first_new <= last_old:
        return date
    return (day.fromisoformat(last_old) + timedelta(days=1)).isoformat()


def rows_for(symbol: str, cf: dict, fetched_at: str) -> list[dict]:
    confirmed, _ = corroborated(cf)
    return [
        {"symbol": symbol, "dt": date, "kind": "split", "amount": ratio,
         "ingested_at": fetched_at}
        for date, ratio in confirmed
    ]


def ingest_splits(symbols: dict[str, int] | None = None, as_of: str | None = None,
                  data_dir: str | None = None) -> int:  # pragma: no cover - network
    """Read every filer's splits out of the bulk companyfacts archive.

    One pass over the archive the fundamentals ingest already downloads, rather
    than a request per company.
    """
    import os
    from datetime import UTC, datetime

    import polars as pl

    from src.ingest.edgar import bulk_companyfacts

    as_of = as_of or datetime.now(UTC).date().isoformat()
    ts = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))

    if symbols is None:
        from src.ingest.symbols import fetch_symbols

        symbols = {r["ticker"].upper(): int(r["cik"])
                   for r in fetch_symbols() if r.get("ticker") and r.get("cik")}

    fetch = bulk_companyfacts(data_dir=data_dir)
    rows: list[dict] = []
    rejected = 0
    for ticker, cik in sorted(symbols.items()):
        try:
            cf = fetch(cik)
        except Exception:  # noqa: BLE001 - a filer the archive does not carry
            continue
        ok, bad = corroborated(cf)
        rejected += len(bad)
        rows.extend(
            {"symbol": ticker, "dt": date, "kind": "split", "amount": ratio, "ingested_at": ts}
            for date, ratio in ok
        )

    out = root / "silver" / "corporate_actions" / f"dt={as_of}"
    out.mkdir(parents=True, exist_ok=True)
    schema = {"symbol": pl.Utf8, "dt": pl.Utf8, "kind": pl.Utf8, "amount": pl.Float64,
              "ingested_at": pl.Utf8}
    pl.DataFrame(rows, schema=schema).write_parquet(out / "data.parquet")
    if rejected:
        print(f"[splits] {rejected} declared split(s) skipped: the filed share counts "
              f"do not corroborate the tagged ratio", flush=True)
    return len(rows)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    from src.ingest.symbols import fetch_symbols

    wanted = {s.upper() for s in sys.argv[1:]}
    all_syms = {r["ticker"].upper(): int(r["cik"])
                for r in fetch_symbols() if r.get("ticker") and r.get("cik")}
    picked = {k: v for k, v in all_syms.items() if not wanted or k in wanted}
    print(f"companies: {len(picked)}")
    print(f"rows -> silver: {ingest_splits(picked)}")

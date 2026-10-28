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


def corroborated(cf: dict) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """(confirmed, rejected) splits — those the filed share counts agree with:
    a restated period where there is one, else the counts either side."""
    confirmed, rejected = [], []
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
        (confirmed if off <= _TOLERANCE else rejected).append((date, ratio))
    return confirmed, rejected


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

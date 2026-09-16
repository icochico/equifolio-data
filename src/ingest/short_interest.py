"""FINRA consolidated equity short interest.

Broker-dealers report short positions twice a month; FINRA consolidates them
across exchange-listed and OTC securities and publishes on the 7th business day
after the settlement date. ~22,500 securities per settlement date.

**This data is not resellable.** FINRA's Equity Data terms permit redistribution
only for "non-commercial personal or professional use", forbid charging an end
user any fee for it, and require FINRA be named as the source. It therefore backs
our own products and is withheld from customer keys — see `api/licensing.py`,
which is the same gate the unlicensed price feeds sit behind. Ingesting it is
still worth it: the alternative is a per-symbol call to a vendor on every page
view, with that vendor's rate limit and no history.

The API caps a response at 5,000 rows and reports the true size in the
`record-total` header, so each window is paged rather than requested whole.

CLI:  python -m src.ingest.short_interest 2026-08 2026-07
"""
from __future__ import annotations

import csv
import io
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from src.ingest.base import BaseScraper

URL = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"

#: The API refuses a larger page; the total is read from `record-total`.
PAGE = 5000

#: Attribution FINRA's terms require wherever this data or anything derived from
#: it is shown.
ATTRIBUTION = "Source: FINRA"

COLUMNS = ("symbol", "settlement_date", "short_interest", "avg_daily_volume",
           "days_to_cover")


def parse_csv(text: str) -> list[dict]:
    """Parse one page of FINRA CSV into canonical rows.

    Only the five fields the `short_interest` table holds are kept. A row
    without a symbol or a settlement date carries no fact; a row whose numbers
    will not parse keeps the ones that do, because a missing average volume is
    not a reason to discard a real short position.
    """
    rows: list[dict] = []
    for r in csv.DictReader(io.StringIO(text)):
        symbol = (r.get("symbolCode") or "").strip().upper()
        settled = (r.get("settlementDate") or "").strip()[:10]
        if not symbol or len(settled) != 10:
            continue
        rows.append({
            "symbol": symbol,
            "settlement_date": settled,
            "short_interest": _int(r.get("currentShortPositionQuantity")),
            "avg_daily_volume": _int(r.get("averageDailyVolumeQuantity")),
            "days_to_cover": _float(r.get("daysToCoverQuantity")),
        })
    return rows


def _int(v) -> int:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return 0


def _float(v) -> float | None:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None  # absent, not zero: a zero days-to-cover is a real figure


def month_bounds(month: str) -> tuple[str, str]:
    """`YYYY-MM` → (first day, last day) as ISO dates."""
    import calendar

    year, mon = (int(p) for p in month.split("-")[:2])
    last = calendar.monthrange(year, mon)[1]
    return f"{year:04d}-{mon:02d}-01", f"{year:04d}-{mon:02d}-{last:02d}"


def recent_months(count: int, today=None) -> list[str]:
    """The `count` most recent `YYYY-MM` months, newest first."""
    from datetime import UTC, datetime

    today = today or datetime.now(UTC).date()
    out, y, m = [], today.year, today.month
    for _ in range(count):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def _request(start: str, end: str, offset: int) -> tuple[str, int]:
    """One page. Returns (csv text, total records available for the window)."""
    body = json.dumps({
        "limit": PAGE,
        "offset": offset,
        "dateRangeFilters": [
            {"fieldName": "settlementDate", "startDate": start, "endDate": end}
        ],
    }).encode()
    req = urllib.request.Request(
        URL, data=body,
        headers={"Content-Type": "application/json",
                 "User-Agent": os.environ.get("SEC_USER_AGENT", "findata/0.1")},
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        total = int(resp.headers.get("record-total") or 0)
        return resp.read().decode("utf-8", "replace"), total


class ShortInterestScraper(BaseScraper):
    source = "finra"
    dataset = "short_interest"

    def __init__(self, months: list[str], data_dir=None) -> None:
        super().__init__(data_dir)
        self.months = months

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for month in self.months:
            start, end = month_bounds(month)
            offset, total = 0, None
            while total is None or offset < total:
                target = bdir / f"{month}_{offset:06d}.csv"
                if target.exists():
                    # Bronze is immutable, but the page count still has to be
                    # known to advance, so a cached page is read rather than
                    # re-fetched and the total re-derived from the next call.
                    offset += PAGE
                    if total is None:
                        total = _peek_total(start, end)
                    continue
                try:
                    text, reported = _request(start, end, offset)
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        break
                    raise
                total = reported if total is None else total
                if not text.strip() or text.count("\n") <= 1:
                    break  # header only: nothing left in this window
                target.write_text(text, encoding="utf-8")
                offset += PAGE
        return bdir

    def parse(self, bronze_dir: Path) -> object:
        import polars as pl

        rows: list[dict] = []
        for f in sorted(bronze_dir.glob("*.csv")):
            rows += parse_csv(f.read_text(encoding="utf-8"))
        return pl.DataFrame(rows, schema={
            "symbol": pl.Utf8, "settlement_date": pl.Utf8,
            "short_interest": pl.Int64, "avg_daily_volume": pl.Int64,
            "days_to_cover": pl.Float64,
        }).unique(subset=["symbol", "settlement_date"], keep="last")


def _peek_total(start: str, end: str) -> int:  # pragma: no cover - network
    return _request(start, end, 0)[1]


def ingest_short_interest(months: list[str] | None = None, as_of: str | None = None,
                          data_dir: str | None = None) -> int:  # pragma: no cover - network
    from datetime import UTC, datetime

    as_of = as_of or datetime.now(UTC).date().isoformat()
    scraper = ShortInterestScraper(months or recent_months(2), data_dir=data_dir)
    df = scraper.parse(scraper.fetch(as_of))
    scraper.write_silver(df, as_of)
    return len(df)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import sys

    months = sys.argv[1:] or recent_months(2)
    print(f"ingesting FINRA short interest: {months}")
    print(f"rows -> silver: {ingest_short_interest(months)}  ({ATTRIBUTION})")

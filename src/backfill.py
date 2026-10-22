"""Historical backfill over a date range.

- Ownership (Form 4 / 13F / 13D-G): iterate the EDGAR daily index across [start, end]
  and ingest each day's filings (accession-driven), loading each date's silver
  partition. This is what gives the 13F time-series metrics (new/closed positions)
  multiple quarters of history. Non-filing days (weekend/holiday) are no-ops — and,
  unlike the nightly runner, there is NO seed fallback (a fallback would pollute a
  historical partition with current filings).
- Crypto: one full-history fetch (all bars the exchange returns) so the price
  analytics (52-week, 1-year, volatility) have enough of a series.

Fundamentals need no date-range backfill: companyfacts is already full-history, so
ingesting the symbol universe backfills every period at once.
"""
from __future__ import annotations

import os
from datetime import date, timedelta


def date_range(start, end) -> list[date]:
    """Inclusive dates from `start` to `end` (each a date or ISO string)."""
    s = date.fromisoformat(start) if isinstance(start, str) else start
    e = date.fromisoformat(end) if isinstance(end, str) else end
    if e < s:
        return []
    return [s + timedelta(days=i) for i in range((e - s).days + 1)]


def _iso(ymd: str) -> str:
    return f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"


# dataset -> (matching daily-index forms, needs cusip_map)
_OWNERSHIP = {
    "insider_transactions": ({"4", "4/A"}, False),
    "institutional_holdings": ({"13F-HR", "13F-HR/A"}, True),
    "activist_positions": ({"SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A", "SCHEDULE 13D",
                            "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A"}, True),
}


def backfill_ownership(pg_conn, ch_client, start, end, *, datasets=None,
                       data_dir=None, cap: int | None = None) -> dict[str, dict[str, int]]:
    """Backfill ownership over [start, end]. One daily-index fetch per date; per-form
    accession-driven ingest; load each dataset's partition when a client is given.
    Returns {date: {dataset: rows}}."""
    from src.db import pg
    from src.ingest import daily_index
    from src.ingest.activist import ingest_activist_filings
    from src.ingest.form4 import ingest_insider_filings
    from src.ingest.thirteenf import drop_superseded, ingest_institutional_filings
    from src.load import clickhouse

    targets = datasets or list(_OWNERSHIP)
    cmap = pg.cusip_map(pg_conn) if pg_conn is not None else {}
    cap = cap if cap is not None else int(os.environ.get("OWNERSHIP_MAX_FILERS", "1000"))

    restated: list[tuple[int, str]] = []

    def _ingest(dataset, filings, as_of):
        if dataset == "insider_transactions":
            return ingest_insider_filings(filings, as_of=as_of, data_dir=data_dir)
        if dataset == "institutional_holdings":
            return ingest_institutional_filings(filings, cusip_map=cmap, as_of=as_of,
                                                data_dir=data_dir, restated=restated)
        return ingest_activist_filings(filings, cusip_map=cmap, as_of=as_of, data_dir=data_dir)

    results: dict[str, dict[str, int]] = {}
    for d in date_range(start, end):
        as_of = d.isoformat()
        rows = daily_index.fetch_daily_index(d)
        day: dict[str, int] = {}
        for dataset in targets:
            forms, _ = _OWNERSHIP[dataset]
            want = {f.upper() for f in forms}
            filings = [{"cik": r["cik"], "company": r["company"], "form": r["form"],
                        "accession": r["accession"], "filed": _iso(r["date"])}
                       for r in rows if r["form"].upper() in want][:cap]
            restated.clear()
            n = _ingest(dataset, filings, as_of) if filings else 0
            if n and ch_client is not None:
                # Read before the load: the restated rows land after it.
                since = (ch_client.query("SELECT toString(now())").result_rows[0][0]
                         if restated else None)
                try:
                    clickhouse.load(ch_client, dataset, as_of)
                except FileNotFoundError:
                    pass
                # A restatement replaces its quarter's earlier report whole.
                if since:
                    drop_superseded(ch_client, restated, since)
            day[dataset] = n
        results[as_of] = day
    return results


def backfill_crypto(ch_client, pairs=None, provider=None, data_dir=None) -> int:
    """Full-history crypto OHLCV -> load, so the price-analytics metrics have a long
    enough series. Returns bar count."""
    from datetime import UTC, datetime

    import pyarrow.parquet as pq

    from src.ingest.crypto import DEFAULT_PAIRS, CryptoScraper
    from src.load import clickhouse

    as_of = datetime.now(UTC).date().isoformat()
    silver = CryptoScraper(pairs or DEFAULT_PAIRS, provider=provider,
                           full_history=True, data_dir=data_dir).run(as_of)
    n = pq.read_metadata(silver).num_rows
    if ch_client is not None and n:
        clickhouse.load(ch_client, "crypto_ohlcv", as_of)
    return n


def backfill_market_series(ch_client, data_dir: str) -> int:
    """Full-history bars for the market Fear & Greed's index series -> load.
    Returns bar count.

    `data_dir` keeps this run's silver partition apart from the nightly
    ingest's, which is written under the same date."""
    from datetime import UTC, datetime

    import pyarrow.parquet as pq

    from src.ingest.eod import EodScraper
    from src.load import clickhouse
    from src.runtime import MARKET_SERIES

    as_of = datetime.now(UTC).date().isoformat()
    silver = EodScraper(list(MARKET_SERIES), provider="yahoo", full_history=True,
                        data_dir=data_dir).run(as_of)
    n = pq.read_metadata(silver).num_rows
    if ch_client is not None and n:
        clickhouse.load(ch_client, "eod", as_of, data_dir=data_dir)
    return n

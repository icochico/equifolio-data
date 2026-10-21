"""When the security trading under each ticker began trading under it.

Exchanges reuse tickers. SPCX was the Tuttle SPAC ETF until April 2026 and
SpaceX from 12 June 2026; ABX was Barrick until December 2025, then Abacus
Global Management; AI was Arlington Asset, then C3.ai. Every price keyed by
ticker alone — IEX bars, the fails-to-deliver marks — runs the two together,
and a return or a volatility across the join is fiction: SpaceX's one-week
return read +536%, against the ETF's $22.

The SEC fails-to-deliver file carries each row's CUSIP, whose first six
characters name the issuer. A ticker whose issuer changes after a silence is
a new security. A change without one is the same security re-papered — a
redomicile (Atlassian, 2022), a holding company (GEE Group), a rename — and
keeps its history: those move from one CUSIP to the next within days.

Pure: `security_since` takes fails rows, `build` reads and writes the lake.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

#: Longer than this between the last fail under one issuer and the first under
#: another and the ticker changed hands. Re-papering is continuous (Atlassian,
#: GEE Group: the next day); a reuse leaves a gap of months (SPCX: 69 days).
REUSE_GAP_DAYS = 30


def security_since(rows) -> dict[str, dict]:
    """{symbol: {since, issuer, prior_issuer}} for tickers whose current
    security began after another's. `rows` are (symbol, cusip, settlement_date,
    description); dates as `date`. Pure."""
    seg: dict[tuple[str, str], list] = {}
    names: dict[tuple[str, str], str] = {}
    for symbol, cusip, day, description in rows:
        if not symbol or not cusip or day is None:
            continue
        key = (symbol, str(cusip)[:6])
        s = seg.setdefault(key, [day, day])
        s[0], s[1] = min(s[0], day), max(s[1], day)
        names.setdefault(key, description or "")
    by_symbol: dict[str, list] = defaultdict(list)
    for (symbol, c6), (first, last) in seg.items():
        by_symbol[symbol].append((first, last, c6))
    out: dict[str, dict] = {}
    for symbol, spans in by_symbol.items():
        current = max(spans, key=lambda s: s[1])
        earlier = [s for s in spans if s[2] != current[2] and s[1] < current[0]]
        if not earlier:
            continue
        prior = max(earlier, key=lambda s: s[1])
        if (current[0] - prior[1]).days > REUSE_GAP_DAYS:
            out[symbol] = {"since": current[0], "issuer": names[(symbol, current[2])],
                           "prior_issuer": names[(symbol, prior[2])]}
    return out


def drop_before(frame, since: dict[str, dict], date_col: str = "dt"):
    """`frame` without rows from before each symbol's current security.

    A fails row settles a day or two after the close it prints, so the first
    fail is a little after the first session; marks dated within a week
    before it are kept."""
    import polars as pl

    if not since:
        return frame
    starts = pl.DataFrame({"symbol": list(since),
                           "_since": [v["since"] for v in since.values()]},
                          schema={"symbol": pl.Utf8, "_since": pl.Date})
    return (frame.join(starts, on="symbol", how="left")
            .filter(pl.col("_since").is_null()
                    | (pl.col(date_col) >= pl.col("_since") - pl.duration(days=7)))
            .drop("_since"))


def from_silver(data_dir: str) -> dict[str, dict]:  # pragma: no cover - reads the lake
    import glob
    import os

    import polars as pl

    files = sorted(glob.glob(os.path.join(data_dir, "silver", "ftd", "dt=*", "*.parquet")))
    if not files:
        return {}
    df = (pl.scan_parquet(files, extra_columns="ignore", missing_columns="insert")
          .select("symbol", "cusip", "settlement_date", "description").collect()
          .with_columns(pl.col("settlement_date").cast(pl.Utf8).str.to_date(strict=False)))
    return security_since(df.iter_rows())


def build(ch, as_of: str, data_dir: str | None = None) -> int:  # pragma: no cover - lake + db
    """Write the current table of reused tickers and load it."""
    import os
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse

    root = data_dir or os.environ.get("DATA_DIR", "./data")
    started = ch.query("SELECT now()").result_rows[0][0]
    since = from_silver(root)
    out = Path(root) / "silver" / "ticker_epochs" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame([{"symbol": s, "since": v["since"], "issuer": v["issuer"],
                   "prior_issuer": v["prior_issuer"], "as_of": date.fromisoformat(as_of)}
                  for s, v in since.items()],
                 schema={"symbol": pl.Utf8, "since": pl.Date, "issuer": pl.Utf8,
                         "prior_issuer": pl.Utf8, "as_of": pl.Date}).write_parquet(out)
    n = clickhouse.load(ch, "ticker_epochs", as_of)
    # A ticker no longer reused (a mistaken epoch fixed) must not keep one.
    clickhouse.replace_older(ch, "ticker_epochs", started, n)
    return n

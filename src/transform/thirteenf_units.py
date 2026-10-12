"""Repair 13F filings whose value column arrived in the wrong unit, after load.

The bulk ingest corrects them as it parses (`thirteenf_bulk._normalise_units`),
but the daily crawl reads one filing at a time and has no market to measure a
filing against, and the SEC publishes a quarter's bulk set months after the
filings themselves. CalSTRS's June 2026 13F — 6.4 billion Apple shares worth
$22M — came in by the crawl, so the bulk guard never saw it.

This runs over the loaded table instead, a quarter at a time, with the same
rule: each filer's rows are scored against the cross-filer median price for
the same CUSIP. Corrected rows are re-inserted; `institutional_holdings` is a
ReplacingMergeTree on (symbol, period_end, holder_cik), so the newer row
supersedes the bad one.

  python -m src.transform.thirteenf_units [since]
"""
from __future__ import annotations

import sys

_COLUMNS = ["holder_cik", "holder_name", "symbol", "cusip", "issuer", "period_end",
            "shares", "value", "filed"]


def corrected(frame):
    """The rows of `frame` (one quarter) whose filing needed a unit correction,
    with the correction applied. Pure."""
    import polars as pl

    from src.ingest.thirteenf_bulk import _normalise_units

    fixed = _normalise_units(frame, key="holder_cik")
    joined = fixed.join(frame.select("holder_cik", "cusip",
                                     pl.col("shares").alias("_s0"), pl.col("value").alias("_v0")),
                        on=["holder_cik", "cusip"], how="left")
    return (joined
            .filter((pl.col("shares") != pl.col("_s0")) | (pl.col("value") != pl.col("_v0")))
            .drop("_s0", "_v0"))


def repair(ch, since: str = "2023-01-01") -> dict[str, int]:  # pragma: no cover - db
    """Correct every quarter from `since`; returns rows re-inserted per quarter."""
    import polars as pl

    periods = [str(r[0]) for r in ch.query(
        "SELECT DISTINCT period_end FROM institutional_holdings "
        "WHERE period_end >= {s:Date} AND period_end <= today() ORDER BY period_end",
        parameters={"s": since}).result_rows]
    done: dict[str, int] = {}
    for pe in periods:
        res = ch.query(
            f"SELECT {', '.join(_COLUMNS)} FROM institutional_holdings FINAL "
            "WHERE period_end = {p:Date}", parameters={"p": pe})
        frame = pl.DataFrame(res.result_rows, schema=_COLUMNS, orient="row")
        if frame.is_empty():
            continue
        fix = corrected(frame)
        if fix.height:
            ch.insert("institutional_holdings", fix.select(_COLUMNS).rows(),
                      column_names=_COLUMNS)
        done[pe] = fix.height
        print(f"[13f-units] {pe}: {fix.height:,} rows corrected "
              f"({fix['holder_cik'].n_unique() if fix.height else 0} filings)", flush=True)
    return done


if __name__ == "__main__":  # pragma: no cover - operator entry point
    from src.cli import _ch_client

    print(repair(_ch_client(), sys.argv[1] if len(sys.argv) > 1 else "2023-01-01"))

"""Rebuild silver from bronze — no network.

Bronze holds the raw companyfacts JSON exactly as SEC returned it, so silver is
always reproducible from it. This is the documented recovery path ("if parsing
breaks, fix the parser and re-run from bronze — never hand-edit silver") and it
also rebuilds a partition after a bad/partial run without re-downloading tens of
GB from SEC.

    python -m src.ingest.reparse 2026-08-05
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from src.transform import normalize


def reparse_partition(as_of: str, cik_to_ticker: dict[str, str | list[str]] | None = None,
                      data_dir=None, chunk_size: int = 250, fx=None) -> tuple[int, int]:
    """Re-standardize every bronze companyfacts file for `as_of` into silver.

    Returns (rows_written, companies). Silver is fully rewritten from bronze, so a
    partial/clobbered partition is restored exactly."""
    import polars as pl

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    bronze = root / "bronze" / "edgar" / "financials_std" / f"dt={as_of}"
    outdir = root / "silver" / "financials_std" / f"dt={as_of}"
    if not bronze.is_dir():
        raise FileNotFoundError(bronze)
    outdir.mkdir(parents=True, exist_ok=True)
    for stale in outdir.glob("*.parquet"):     # full rebuild from source of truth
        stale.unlink()

    cik_to_ticker = cik_to_ticker or {}
    files = sorted(bronze.glob("CIK*.json"))
    rows: list[dict] = []
    total = parts = companies = 0

    def flush() -> None:
        nonlocal rows, total, parts
        if not rows:
            return
        pl.DataFrame(rows).write_parquet(outdir / f"part-reparse-{parts:04d}.parquet")
        total += len(rows)
        parts += 1
        rows = []

    for i, path in enumerate(files, 1):
        cik = path.stem.replace("CIK", "")
        try:
            std = normalize.standardize_company(json.loads(path.read_text()), fx=fx)
        except Exception:  # noqa: BLE001 - a corrupt bronze file shouldn't stop the rebuild
            continue
        if not std:
            continue
        # A CIK can carry SEVERAL tickers — common plus preferred series, or two
        # share classes — and 1,435 of 8,022 do. The ingest path emits a row set
        # per ticker; this one used to take a dict keyed by CIK, which silently
        # kept whichever ticker happened to come last. Rexford's corrected
        # revenue landed on REXR-PC, a preferred series nobody reads, while the
        # stale figure survived untouched under REXR.
        tkrs = cik_to_ticker.get(cik.lstrip("0"), cik_to_ticker.get(cik, ""))
        if isinstance(tkrs, str):
            tkrs = [tkrs]
        for tkr in tkrs or [""]:
            rows += [{**r, "symbol": tkr, "cik": int(cik)} for r in std]
        companies += 1
        if i % chunk_size == 0:
            flush()
    flush()
    return total, companies


def main() -> int:
    as_of = sys.argv[1]
    from src.db import pg
    from src.ingest.symbols import fetch_symbols

    # CIK -> ticker so metrics key on symbol (bronze filenames carry only the CIK)
    from src.cli import _ch_client as _ch
    from src.transform.fx import load_from_clickhouse
    # Foreign filers report in their own currency; without rates they are skipped
    # entirely rather than recorded as dollars. See transform/fx.py.
    fx = load_from_clickhouse(_ch())

    mapping: dict[str, list[str]] = {}
    for sym in fetch_symbols():
        mapping.setdefault(str(sym["cik"]), []).append(str(sym["ticker"]).upper())
    rows, companies = reparse_partition(as_of, cik_to_ticker=mapping, fx=fx)
    print(f"[reparse] {companies} companies -> {rows:,} rows into silver dt={as_of}",
          flush=True)

    from src.cli import _ch_client
    from src.load import clickhouse, compute

    ch = _ch_client()
    ch.command("TRUNCATE TABLE financials_std")
    loaded = clickhouse.load(ch, "financials_std", as_of)
    print(f"[reparse] loaded {loaded:,} rows into ClickHouse", flush=True)
    n = compute.materialize(ch, as_of=as_of)
    syms = ch.query("SELECT count(DISTINCT symbol) FROM metric_values "
                    "WHERE symbol != ''").result_rows[0][0]
    print(f"[reparse] computed {n} metrics across {syms:,} symbols", flush=True)
    _ = pg
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

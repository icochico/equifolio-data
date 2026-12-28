"""Add newly mapped fields to financials_std from bronze, without touching the rest.

When facts.yaml gains a field, the nightly ingest only re-normalizes companies
that filed something new, so every other company's history stays without it.
`reparse` would fix that but rebuilds the whole table (it truncates first).
This instead normalizes each company's newest bronze companyfacts, keeps only
the named fields, writes them to their own silver partition — so a rebuild
from silver keeps them — and inserts just those rows. Existing fields are not
read, rewritten or deleted.

    python -m src.ingest.backfill_fields FIELD[,FIELD...] PARTITION
    python -m src.ingest.backfill_fields operating_lease_liability,minority_interest claims-20261012
    python -m src.ingest.backfill_fields profit_loss whole-20261228 --bulk

Older bronze partitions are packed away, so `--bulk` reads every company from
the SEC's companyfacts archive (edgar.bulk_companyfacts) instead.

Tickers come from the CIK-to-symbol pairs already in financials_std, so the new
rows key on exactly the symbols the existing ones do.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from src.transform import normalize


def newest_bronze(root: Path) -> dict[str, Path]:
    """CIK -> its newest companyfacts file across the unpacked bronze partitions."""
    newest: dict[str, Path] = {}
    for part in sorted(p for p in (root / "bronze" / "edgar" / "financials_std").glob("dt=*")
                       if p.is_dir()):
        for f in part.glob("CIK*.json"):
            newest[f.stem.replace("CIK", "")] = f  # later partitions win
    return newest


def rows_for(path: Path, fields: set[str], tickers: list[str], fx=None) -> list[dict]:
    """Standardized rows for the named fields, one set per ticker the CIK carries."""
    return rows_from(json.loads(path.read_text()), int(path.stem.replace("CIK", "")), fields, tickers, fx)


def rows_from(facts: dict, cik: int, fields: set[str], tickers: list[str], fx=None) -> list[dict]:
    keep = [r for r in normalize.standardize_company(facts, fx=fx) if r["field"] in fields]
    return [{**r, "symbol": t, "cik": cik} for t in tickers for r in keep]


def main() -> int:
    import polars as pl

    from src.cli import _ch_client
    from src.load import clickhouse
    from src.transform.fx import load_from_clickhouse

    fields = {f.strip() for f in sys.argv[1].split(",") if f.strip()}
    partition = sys.argv[2]
    mapped = {m["field"] for m in normalize.load_map()}
    unknown = fields - mapped
    if unknown:
        raise SystemExit(f"not in gaap_map.yaml: {sorted(unknown)} (rebuild it from facts.yaml)")

    root = Path(os.environ.get("DATA_DIR", "./data"))
    ch = _ch_client()
    tickers: dict[int, list[str]] = {}
    for cik, syms in ch.query(
            "SELECT cik, groupUniqArray(symbol) FROM financials_std FINAL "
            "WHERE symbol != '' GROUP BY cik").result_rows:
        tickers[int(cik)] = sorted(syms)
    fx = load_from_clickhouse(ch)

    out = root / "silver" / "financials_std" / f"dt={partition}"
    out.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    parts = total = companies = 0

    def flush() -> None:
        nonlocal rows, parts, total
        if rows:
            pl.DataFrame(rows).write_parquet(out / f"part-{parts:04d}.parquet")
            total += len(rows)
            parts += 1
            rows = []

    if "--bulk" in sys.argv[3:]:
        from src.ingest.edgar import bulk_companyfacts

        fetch = bulk_companyfacts(root)
        files = {str(cik): None for cik in tickers}
    else:
        files = newest_bronze(root)
    for i, (cik, path) in enumerate(sorted(files.items()), 1):
        syms = tickers.get(int(cik))
        if not syms:
            continue
        try:
            got = (rows_for(path, fields, syms, fx=fx) if path is not None
                   else rows_from(fetch(int(cik)), int(cik), fields, syms, fx=fx))
        except Exception:  # noqa: BLE001 - one bad file must not stop the backfill
            continue
        if got:
            rows += got
            companies += 1
        if i % 500 == 0:
            flush()
            print(f"[backfill] {i:,}/{len(files):,} files, {companies:,} companies", flush=True)
    flush()
    loaded = clickhouse.load(ch, "financials_std", partition, data_dir=str(root))
    print(f"[backfill] {sorted(fields)}: {companies:,} companies, {total:,} rows in silver "
          f"dt={partition}, {loaded:,} inserted", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

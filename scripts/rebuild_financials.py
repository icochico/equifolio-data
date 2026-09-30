"""Re-standardize every filer's financials with the current normalizer, then
load, re-read splits and recompute the stored metrics.

Run after a change to the registry or to `transform/normalize.py` that should
reach history, not only new filings: the nightly ingest re-reads a company
only when it files something new. Reads SEC's bulk companyfacts archive (one
download), writes a silver partition of its own and loads it without
truncating: `financials_std` keeps every filing's version of a figure, and
readers take the latest filing per period.

  python scripts/rebuild_financials.py [as_of]
"""
from __future__ import annotations

import os
import sys
from datetime import UTC, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    as_of = sys.argv[1] if len(sys.argv) > 1 else "rebuild-" + datetime.now(UTC).strftime("%Y%m%d")
    from src.cli import _ch_client
    from src.db import pg
    from src.ingest.edgar import bulk_companyfacts, ingest_fundamentals
    from src.ingest.splits import ingest_splits
    from src.load import clickhouse, compute
    from src.transform.fx import load_from_clickhouse

    ch = _ch_client()
    with pg.connect() as conn:
        symbols = pg.all_symbols(conn)
    print(f"[rebuild] {len(symbols):,} symbols", flush=True)
    fetch = bulk_companyfacts()
    rows, changed, _ = ingest_fundamentals(symbols, as_of, state={}, fx=load_from_clickhouse(ch),
                                           fetch=fetch, keep_bronze=False)
    print(f"[rebuild] {rows:,} rows for {len(changed):,} companies -> silver dt={as_of}", flush=True)
    print(f"[rebuild] loaded {clickhouse.load(ch, 'financials_std', as_of):,} rows", flush=True)

    n = ingest_splits({s["ticker"].upper(): int(s["cik"]) for s in symbols}, as_of=as_of)
    print(f"[rebuild] {n:,} corroborated splits; loaded "
          f"{clickhouse.load(ch, 'corporate_actions', as_of):,}", flush=True)

    m = compute.materialize(ch, symbols=sorted(set(changed)))
    print(f"[rebuild] recomputed {m} metrics", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""One-shot full-universe fundamentals ingest: SEC symbol master -> silver -> load
-> compute. Chunked so memory stays bounded; safe to re-run (change detection skips
companies that haven't filed since last time).

    python scripts/ingest_universe.py [as_of] [--no-bronze] [--limit N]
"""
from __future__ import annotations

import os
import sys
import time
from datetime import UTC, datetime


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    as_of = args[0] if args else datetime.now(UTC).date().isoformat()
    keep_bronze = "--no-bronze" not in sys.argv
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])

    from src.cli import _ch_client
    from src.db import pg
    from src.ingest.edgar import ingest_fundamentals
    from src.ingest.symbols import fetch_symbols
    from src.load import clickhouse, compute

    t_all = time.time()
    conn, ch = pg.connect(), _ch_client()

    print(f"[universe] as_of={as_of} keep_bronze={keep_bronze}", flush=True)
    master = fetch_symbols()
    # one row per CIK: many tickers share a filer (share classes), and companyfacts
    # is keyed by CIK — fetching both GOOG and GOOGL would download it twice.
    by_cik: dict[int, dict] = {}
    for s in master:
        by_cik.setdefault(s["cik"], s)
    syms = [{"cik": str(s["cik"]), "ticker": s["ticker"]} for s in by_cik.values()]
    if limit:
        syms = syms[:limit]
    print(f"[universe] {len(master)} tickers -> {len(syms)} distinct filers", flush=True)

    pg.upsert_symbols(conn, [{"ticker": s["ticker"], "cik": int(s["cik"]),
                              "name": s["ticker"], "exchange": ""} for s in syms])
    state = pg.ingest_state_map(conn)
    print(f"[universe] {len(state)} filers already have a watermark", flush=True)

    t0 = time.time()
    rows, changed, new_state = ingest_fundamentals(
        syms, as_of, state=state, chunk_size=250, keep_bronze=keep_bronze,
        full_rebuild=True)
    t_ingest = time.time() - t0
    print(f"[universe] INGEST {rows:,} rows from {len(changed):,} filers "
          f"in {t_ingest/60:.1f} min", flush=True)
    pg.set_ingest_state(conn, list(new_state.items()))

    t0 = time.time()
    loaded = clickhouse.load(ch, "financials_std", as_of)
    print(f"[universe] LOAD {loaded:,} rows in {(time.time()-t0)/60:.1f} min", flush=True)

    t0 = time.time()
    n = compute.materialize(ch, as_of=as_of)
    print(f"[universe] COMPUTE {n} distinct metrics in {(time.time()-t0)/60:.1f} min",
          flush=True)

    syms_done = ch.query(
        "SELECT count(DISTINCT symbol) FROM metric_values WHERE symbol != ''").result_rows[0][0]
    print(f"[universe] DONE in {(time.time()-t_all)/60:.1f} min — "
          f"{syms_done:,} symbols with metrics", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

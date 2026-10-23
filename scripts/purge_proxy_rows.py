"""Delete financials_std rows that were loaded from proxy statements.

`transform.normalize` ignores a proxy's XBRL now (`_is_proxy`), but
financials_std keeps every version of a figure it has loaded and readers take
the latest-filed one. A proxy row loaded before that fix therefore still beats
the 10-K it restated, whatever a re-ingest writes: Doximity's fiscal 2026 net
income kept reading $196.1M from its July proxy beside the 10-K's $196,051K.

A row is a proxy's when its company filed a proxy (14A/14C) that day and SEC's
companyfacts holds nothing else filed that day. A row derived from the proxy (a
fourth quarter differenced from its year) carries the same date and goes too.
Only companyfacts rows are touched — those whose tag is a bare XBRL name; rows
read from a filing directly (`8-K:...`, `6-K:...`) are left alone.

  python scripts/purge_proxy_rows.py DOCS AAPL   # these companies (per-company API)
  python scripts/purge_proxy_rows.py --all       # every company (bulk archive)

Then recomputes the affected companies' metrics (`--no-compute` skips that).
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.transform.normalize import _is_proxy  # noqa: E402

#: (cik, filed) pairs per DELETE statement.
CHUNK = 2000


def proxy_only_dates(cf: dict) -> set[str]:
    """Dates on which this company's companyfacts holds proxy facts and nothing else."""
    proxy: set[str] = set()
    other: set[str] = set()
    for taxonomy in (cf.get("facts") or {}).values():
        for concept in taxonomy.values():
            for points in (concept.get("units") or {}).values():
                for p in points:
                    if p.get("filed"):
                        (proxy if _is_proxy(p) else other).add(p["filed"])
    return proxy - other


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    every = "--all" in sys.argv
    if not args and not every:
        print(__doc__)
        return 2
    from src.cli import _ch_client
    from src.db import pg
    from src.ingest.edgar import bulk_companyfacts
    from src.load import compute
    from src.transform import normalize

    ch = _ch_client()
    with pg.connect() as conn:
        symbols = pg.all_symbols(conn)
    if not every:
        wanted = {a.upper() for a in args}
        symbols = [s for s in symbols if s["ticker"].upper() in wanted]
    fetch = bulk_companyfacts() if every else normalize._fetch

    pairs: list[tuple[int, str]] = []
    tickers: dict[int, list[str]] = {}
    for s in symbols:
        tickers.setdefault(int(s["cik"]), []).append(s["ticker"].upper())
    for cik in tickers:
        try:
            cf = fetch(str(cik).zfill(10))
        except Exception:  # noqa: BLE001 - one company's fetch failure isn't fatal
            continue
        pairs += [(cik, d) for d in sorted(proxy_only_dates(cf))]
    print(f"[purge] {len(pairs):,} proxy filing dates across "
          f"{len({c for c, _ in pairs}):,} companies", flush=True)

    hit: set[int] = set()
    for i in range(0, len(pairs), CHUNK):
        chunk = pairs[i:i + CHUNK]
        keys = ", ".join(f"({cik}, toDate('{d}'))" for cik, d in chunk)
        where = f"(cik, filed) IN ({keys}) AND position(tag, ':') = 0"
        n = ch.query("SELECT count(), groupUniqArray(cik) FROM financials_std "
                     f"WHERE {where}").result_rows[0]
        if n[0]:
            ch.command(f"DELETE FROM financials_std WHERE {where}")
            hit.update(n[1])
            print(f"[purge] deleted {n[0]:,} rows", flush=True)

    affected = sorted({t for c in hit for t in tickers.get(int(c), [])})
    print(f"[purge] {len(affected):,} symbols had proxy rows: {', '.join(affected[:30])}"
          + (" ..." if len(affected) > 30 else ""), flush=True)
    if affected and "--no-compute" not in sys.argv:
        print(f"[purge] recomputed {compute.materialize(ch, symbols=affected)} metrics", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

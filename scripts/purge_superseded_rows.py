"""After a full re-ingest, delete the old rows that still outrank the new ones.

financials_std is append-only and readers take the latest-filed value per
period. A re-ingest writes what the current normalizer produces, but an old row
it no longer produces stays, and if that row carries a LATER filing date it is
still the one served: a proxy's rounded net income, total equity in place of
parent equity, a Q4 from the wrong tag. The audit (scripts/audit_accuracy.py)
found ~4,200 such values at 1,217 companies.

A row is deleted when all of these hold:
  * it was loaded before the re-ingest (`ingested_at < --since`);
  * the re-ingest wrote the same (symbol, field, period) — so the company was
    re-read and the current figure exists;
  * its filing date is later than every re-ingested row's for that period, so
    it would be served instead;
  * its value differs from the served re-ingested one by more than 0.5%;
  * its tag is a bare XBRL name and companyfacts holds facts filed that day for
    the company. A row from a filing companyfacts never took in (read from the
    filing itself, `ingest/filing_xbrl`) is kept: nothing re-ingested it.

  python scripts/purge_superseded_rows.py --since "2026-10-23 18:46:45"          # dry run
  python scripts/purge_superseded_rows.py --since "2026-10-23 18:46:45" --apply

Writes the candidate rows to --out (parquet) either way.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Rows per DELETE statement.
CHUNK = 2000
REL_TOL = 0.005


def filing_dates(zf: zipfile.ZipFile, cik: int) -> set[str]:
    """Every filing date companyfacts holds a fact from, for one company."""
    try:
        cf = json.load(io.BytesIO(zf.read(f"CIK{cik:010d}.json")))
    except KeyError:
        return set()
    out: set[str] = set()
    for taxonomy in (cf.get("facts") or {}).values():
        for concept in taxonomy.values():
            for points in (concept.get("units") or {}).values():
                out.update(p["filed"] for p in points if p.get("filed"))
    return out


def candidates_sql(since: str) -> str:
    return f"""
    WITH fresh AS (
      SELECT symbol, field, period_end, period_type,
             max(filed) AS fresh_filed, argMax(value, filed) AS fresh_value
      FROM financials_std
      WHERE ingested_at >= '{since}' AND position(tag, ':') = 0
      GROUP BY symbol, field, period_end, period_type)
    SELECT o.symbol, any(o.cik), o.field, toString(o.period_end), o.period_type,
           toString(o.filed), any(o.tag), argMax(o.value, o.ingested_at),
           any(f.fresh_value), toString(any(f.fresh_filed))
    FROM financials_std AS o
    INNER JOIN fresh AS f
      ON f.symbol = o.symbol AND f.field = o.field
     AND f.period_end = o.period_end AND f.period_type = o.period_type
    WHERE o.ingested_at < '{since}' AND position(o.tag, ':') = 0 AND o.filed > f.fresh_filed
    GROUP BY o.symbol, o.field, o.period_end, o.period_type, o.filed"""


def dropped_face_value_sql(since: str) -> str:
    """Old face-value debt totals the re-ingest no longer writes.

    `normalize._face_value_footnote_gives_way` drops a DebtInstrumentCarryingAmount
    total that the period's discount reconciles to the balance-sheet lines, so
    the re-ingest writes no total for that period and `candidates_sql`, which
    needs a re-ingested row to compare, never sees the old one; it would keep
    being served (Nebius: $4,836.8M against $4,127.7M of lines). A period where
    the re-ingest wrote the discount and no total is one where the rule fired.
    """
    return f"""
    WITH fresh AS (
      SELECT symbol, period_end, period_type,
             countIf(field = 'debt_discount') AS discounts,
             countIf(field = 'debt_total') AS totals
      FROM financials_std
      WHERE ingested_at >= '{since}' AND field IN ('debt_discount', 'debt_total')
      GROUP BY symbol, period_end, period_type)
    SELECT o.symbol, any(o.cik), o.field, toString(o.period_end), o.period_type,
           toString(o.filed), any(o.tag), argMax(o.value, o.ingested_at), NULL, NULL
    FROM financials_std AS o
    INNER JOIN fresh AS f
      ON f.symbol = o.symbol AND f.period_end = o.period_end AND f.period_type = o.period_type
    WHERE o.ingested_at < '{since}' AND o.field = 'debt_total'
      AND o.tag = 'DebtInstrumentCarryingAmount' AND f.discounts > 0 AND f.totals = 0
    GROUP BY o.symbol, o.field, o.period_end, o.period_type, o.filed
    ORDER BY o.symbol, o.period_end"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="when the re-ingest started (ClickHouse time)")
    ap.add_argument("--zip", default=os.path.join(os.environ.get("DATA_DIR", "./data"),
                                                  "bulk", "companyfacts.zip"))
    ap.add_argument("--out", default="superseded_rows.parquet")
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    import polars as pl

    from src.cli import _ch_client
    ch = _ch_client()
    rows = ch.query(candidates_sql(a.since)).result_rows
    print(f"[purge] {len(rows):,} old rows outrank a re-ingested one", flush=True)
    zf = zipfile.ZipFile(a.zip)
    dates: dict[int, set[str]] = {}
    keep = []
    for sym, cik, field, pe, pt, filed, tag, value, fresh, fresh_filed in rows:
        if abs(value - fresh) <= REL_TOL * max(abs(value), abs(fresh), 1.0):
            continue                      # the same figure, later stamped: harmless
        if cik not in dates:
            dates[cik] = filing_dates(zf, int(cik))
        if filed not in dates[cik]:
            continue                      # read from a filing companyfacts lacks: keep
        keep.append({"symbol": sym, "cik": cik, "field": field, "period_end": pe,
                     "period_type": pt, "filed": filed, "tag": tag, "value": value,
                     "current_value": fresh, "current_filed": fresh_filed})
    dropped = ch.query(dropped_face_value_sql(a.since)).result_rows
    print(f"[purge] {len(dropped):,} face-value debt totals the re-ingest dropped", flush=True)
    for sym, cik, field, pe, pt, filed, tag, value, _, _ in dropped:
        keep.append({"symbol": sym, "cik": cik, "field": field, "period_end": pe,
                     "period_type": pt, "filed": filed, "tag": tag, "value": value,
                     "current_value": None, "current_filed": None})
    df = pl.DataFrame(keep, infer_schema_length=None)
    df.write_parquet(a.out)
    if df.is_empty():
        print("[purge] nothing to delete")
        return 0
    print(f"[purge] {len(df):,} stale rows at {df['symbol'].n_unique():,} symbols; by field:")
    print(df.group_by("field").len().sort("len", descending=True).head(15))
    if not a.apply:
        print(f"[purge] dry run; candidates in {a.out}. Rerun with --apply to delete.")
        return 0
    keys = [(r["symbol"], r["field"], r["period_end"], r["period_type"], r["filed"])
            for r in df.iter_rows(named=True)]
    for i in range(0, len(keys), CHUNK):
        tuples = ", ".join(f"('{s}', '{f}', toDate('{pe}'), '{pt}', toDate('{fl}'))"
                           for s, f, pe, pt, fl in keys[i:i + CHUNK])
        ch.command("DELETE FROM financials_std WHERE "
                   f"(symbol, field, period_end, period_type, filed) IN ({tuples}) "
                   f"AND ingested_at < '{a.since}' AND position(tag, ':') = 0")
    print(f"[purge] deleted {len(keys):,} rows; recompute their metrics next", flush=True)
    syms = sorted(df["symbol"].unique().to_list())
    with open(os.path.splitext(a.out)[0] + ".symbols.txt", "w") as fh:
        fh.write("\n".join(syms))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

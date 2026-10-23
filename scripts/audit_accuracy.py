"""Run the accuracy audit by hand (the weekly job is `audit:accuracy`).

The checks live in src/audit/accuracy.py. This adds the ones that need the
app's SQLite database, which the pipeline cannot see:

  app.stock_no_findata    an active common stock findata holds no statements for
  app.price_mismatch      the app's close and findata's differ by over 5% (splits)
  app.fair_value_extreme  a fair value more than 3x, or under a quarter of, the price

  python scripts/audit_accuracy.py [--app-db ../equifolio-api/data/stocks.db]
                                   [--no-store] [--out DIR] [--zip PATH]

Writes DIR/findings.parquet and DIR/summary.md. `--no-store` leaves
audit_findings alone (a trial run that must not become next week's baseline).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.audit import accuracy as A  # noqa: E402


def _ch():
    import clickhouse_connect as cc
    return cc.get_client(host=os.environ.get("AUDIT_CH_HOST", "localhost"),
                         port=int(os.environ.get("CLICKHOUSE_PORT", 8123)),
                         username=os.environ["CLICKHOUSE_USER"],
                         password=os.environ["CLICKHOUSE_PASSWORD"],
                         database=os.environ["CLICKHOUSE_DB"],
                         settings={"max_memory_usage": 6_000_000_000})


def app_checks(ch, app_db: str) -> list[dict]:
    db = sqlite3.connect(app_db)
    out: list[dict] = []
    covered = {r[0] for r in ch.query(
        "SELECT DISTINCT symbol FROM financials_std WHERE field IN ('revenue', 'net_income')"
    ).result_rows}
    for (sym,) in db.execute("SELECT symbol FROM stocks WHERE is_active = 1 "
                             "AND asset_type = 'Stock' "
                             "AND COALESCE(security_type, 'common') = 'common'"):
        if sym not in covered:
            out.append(A._f("app.stock_no_findata", sym, "", ""))
    day = str(ch.query("SELECT max(dt) FROM eod_bars").result_rows[0][0])
    app_close = dict(db.execute("SELECT symbol, close FROM daily_prices WHERE date = ?", (day,)))
    for sym, close in ch.query(f"SELECT symbol, argMax(close, ingested_at) FROM eod_bars "
                               f"WHERE dt = '{day}' GROUP BY symbol").result_rows:
        a = app_close.get(sym)
        if a and close and abs(a - close) > 0.05 * max(a, close):
            out.append(A._f("app.price_mismatch", sym, "close", day, findata=close, app=a))
    for sym, fv, payload in db.execute("SELECT symbol, fair_value, payload FROM fair_values"):
        try:
            p = json.loads(payload or "{}")
        except ValueError:
            continue
        price = p.get("current_price")
        if fv and price and (fv > 3 * price or fv < 0.25 * price):
            out.append(A._f("app.fair_value_extreme", sym, "", "", fair_value=fv, price=price,
                            model_version=p.get("model_version"), reliable=p.get("reliable")))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/audit")
    ap.add_argument("--app-db")
    ap.add_argument("--no-store", action="store_true")
    ap.add_argument("--since", default="2021-01-01")
    ap.add_argument("--zip", default=os.path.join(os.environ.get("DATA_DIR", "./data"),
                                                  "bulk", "companyfacts.zip"))
    a = ap.parse_args()
    import polars as pl

    ch = _ch()
    result = A.run(ch, a.zip, since=a.since, store=not a.no_store)
    print(A.format_report(result))
    os.makedirs(a.out, exist_ok=True)
    rows = []
    if not a.no_store:
        rows = ch.query("SELECT check_id, field, symbol, period_end, detail FROM audit_findings "
                        "WHERE run_date = {d:Date}",
                        parameters={"d": result["run_date"]}).result_rows
    extra = app_checks(ch, a.app_db) if a.app_db else []
    df = pl.DataFrame([{"check": c, "field": f, "symbol": s, "period_end": pe, "detail": d}
                       for c, f, s, pe, d in rows] + extra, infer_schema_length=None)
    df.write_parquet(os.path.join(a.out, "findings.parquet"))
    lines = [f"# Accuracy audit — {result['run_date']}", "", A.format_report(result), "",
             "| check | findings | symbols | previous |", "|---|---:|---:|---:|"]
    lines += [f"| {c['check']} | {c['findings']:,} | {c['symbols']:,} | {c['previous'] or ''} |"
              for c in result["checks"]]
    if extra:
        by = pl.DataFrame(extra).group_by("check").len().sort("len", descending=True)
        lines += ["", "## App-side", ""] + [f"- {r['check']}: {r['len']:,}"
                                            for r in by.iter_rows(named=True)]
    with open(os.path.join(a.out, "summary.md"), "w") as fh:
        fh.write("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Accuracy audit of every company findata serves, against the SEC and itself.

`audit_symbols.py` asks whether the latest filing is present. This asks whether
the figures are RIGHT, for every company at once, so that a defect class shows
up as a count across the universe rather than one company at a time — DOCS,
FLNC, CRBS and SPCX were each a platform-wide bug found on one symbol.

Checks (each finding carries its check id):

  drift.*      What readers are served (the latest-filed value per period) against
               the current normalizer replayed on SEC's companyfacts: rows a past
               normalizer wrote that today's would not (`extra`), figures it would
               add (`missing`), and different values — `superseding` when the
               served row is filed later than the true one, so no re-ingest can
               replace it (the proxy-row shape), else `value`.
  identity.*   Accounting identities on the served data: gross profit, the balance
               sheet, four quarters summing to the year, EPS x shares = net income.
  magnitude.*  A quarter 20x off its neighbours (unit errors), negative revenue.
  coverage.*   App stocks findata has no statements for, by reason; companies
               whose latest periodic filing in companyfacts is newer than ours.
  metric.*     Fundamental metrics that stopped updating, and valuation metrics
               NULL where their inputs exist.
  price.*      findata's close against the app's on the same day (split errors),
               and how current each is.
  app.*        App fair values far from the price.

  python scripts/audit_accuracy.py [--out DIR] [--only drift,identity,...]
                                   [--app-db PATH] [--since 2021-01-01]

Writes DIR/findings.parquet (one row per finding) and DIR/summary.md. Reads
ClickHouse, the bulk companyfacts archive (data/bulk/companyfacts.zip) and,
optionally, the app's SQLite database. Read-only everywhere.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import sys
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Relative tolerance for "the same figure" (0.5%): restatements of a few
#: thousand dollars are not findings, a rounded $196.1M against $196,051K is.
REL_TOL = 0.005
#: Absolute floors under which a difference is noise, by unit.
ABS_TOL = {"per_share": 0.011, "shares": 1_000.0, "currency": 1_000.0}
PER_SHARE = {"eps_basic", "eps_diluted"}
SHARES = {"shares_diluted", "shares_outstanding", "shares_basic"}
#: Fields a reader is most likely to look at; findings on them rank first.
CORE = ("revenue", "net_income", "operating_income", "gross_profit", "eps_diluted",
        "shares_diluted", "operating_cash_flow", "capex", "total_assets",
        "stockholders_equity", "cash_and_equivalents", "total_liabilities")
#: Fundamental metrics that should move with each filing.
FILING_METRICS = ("revenue_growth_yoy", "gross_margin", "operating_margin", "net_margin",
                  "fcf_margin", "roe", "roic", "rule_of_40")
#: Valuation metrics that should move with each price mark.
PRICE_METRICS = ("market_cap", "enterprise_value", "pe_ratio", "price_to_sales",
                 "ev_revenue", "fcf_yield", "price_to_book")
BATCHES = 16

F: list[dict] = []


def add(check: str, symbol: str | None, **kw) -> None:
    F.append({"check": check, "symbol": symbol, **{k: (None if v is None else str(v))
                                                    for k, v in kw.items()}})


def _ch():
    import clickhouse_connect as cc
    return cc.get_client(host=os.environ.get("AUDIT_CH_HOST", "localhost"),
                         port=int(os.environ.get("CLICKHOUSE_PORT", 8123)),
                         username=os.environ["CLICKHOUSE_USER"],
                         password=os.environ["CLICKHOUSE_PASSWORD"],
                         database=os.environ["CLICKHOUSE_DB"],
                         settings={"max_memory_usage": 6_000_000_000})


def _served(since: str, where: str = "1") -> str:
    """The figure each reader is served: the latest-filed value per period."""
    return ("SELECT symbol, any(cik) AS cik_any, field, period_end, period_type,\n"
            "  argMax(value, (filed, ingested_at)) AS v,\n"
            "  argMax(filed, (filed, ingested_at)) AS f,\n"
            "  argMax(tag, (filed, ingested_at)) AS tag\n"
            f"FROM financials_std WHERE period_end >= '{since}' AND {where}\n"
            "GROUP BY symbol, field, period_end, period_type")


def _same(a: float, b: float, field: str) -> bool:
    unit = "per_share" if field in PER_SHARE else "shares" if field in SHARES else "currency"
    d = abs(a - b)
    return d <= ABS_TOL[unit] or d <= REL_TOL * max(abs(a), abs(b))


# --- drift -----------------------------------------------------------------

_ZIP = None
_FX = None


def _init(zip_path: str, fx) -> None:
    global _ZIP, _FX
    _ZIP, _FX = zipfile.ZipFile(zip_path), fx


def _expected(args: tuple[int, str]) -> tuple[int, list[tuple] | None, set[str]]:
    """The current normalizer's rows for one company, from the bulk archive,
    and every filing date companyfacts holds for it."""
    cik, since = args
    from src.transform import normalize
    try:
        cf = json.load(io.BytesIO(_ZIP.read(f"CIK{cik:010d}.json")))
    except KeyError:
        return cik, None, set()
    dates = {p["filed"] for tax in (cf.get("facts") or {}).values() for c in tax.values()
             for pts in (c.get("units") or {}).values() for p in pts if p.get("filed")}
    rows = normalize.standardize_company(cf, fx=_FX)
    return cik, [(r["field"], r["period_end"], r["period_type"], r["value"], r["filed"], r["tag"])
                 for r in rows if r["period_end"] >= since], dates


def check_drift(ch, zip_path: str, since: str, zip_date: str) -> None:
    from src.transform.fx import load_from_clickhouse
    fx = load_from_clickhouse(ch)
    ciks = [r[0] for r in
            ch.query("SELECT DISTINCT cik FROM financials_std WHERE cik > 0").result_rows]
    print(f"[drift] {len(ciks):,} companies", flush=True)
    t0 = time.time()
    expected: dict[int, list[tuple] | None] = {}
    filed_on: dict[int, set[str]] = {}
    with ProcessPoolExecutor(max_workers=max(2, (os.cpu_count() or 4) - 2),
                             initializer=_init, initargs=(zip_path, fx)) as pool:
        for i, (cik, rows, dates) in enumerate(pool.map(_expected, [(c, since) for c in ciks],
                                                        chunksize=16), 1):
            expected[cik], filed_on[cik] = rows, dates
            if i % 1000 == 0:
                print(f"[drift] normalized {i:,} in {time.time() - t0:.0f}s", flush=True)
    for b in range(BATCHES):
        served = ch.query(_served(since, f"cik % {BATCHES} = {b}")).result_rows
        by_cik: dict[int, dict[str, dict[tuple, tuple]]] = defaultdict(lambda: defaultdict(dict))
        for sym, cik, field, pe, pt, v, f, tag in served:
            by_cik[cik][sym][(field, str(pe), pt)] = (v, str(f), tag)
        for cik, syms in by_cik.items():
            exp = expected.get(cik)
            if exp is None:
                for sym in syms:
                    add("drift.not_in_companyfacts", sym, cik=cik)
                continue
            want = {(fl, pe, pt): (v, f, tag) for fl, pe, pt, v, f, tag in exp}
            for sym, got in syms.items():
                for key, (v, f, tag) in got.items():
                    fl, pe, pt = key
                    if ":" in tag or f > zip_date or f not in filed_on[cik]:
                        continue        # read from a filing directly, or newer than the archive
                    if tag == "EntityCommonStockSharesOutstanding":
                        continue        # a cover-page count, dated on the cover: not a statement
                    w = want.get(key)
                    if w is None:
                        add("drift.extra", sym, field=fl, period_end=pe, period_type=pt,
                            served=v, served_filed=f, tag=tag)
                    elif not _same(v, w[0], fl):
                        kind = "drift.superseding" if f > w[1] else "drift.value"
                        add(kind, sym, field=fl, period_end=pe, period_type=pt, served=v,
                            served_filed=f, expected=w[0], expected_filed=w[1], tag=tag,
                            expected_tag=w[2])
                for key, (v, f, tag) in want.items():
                    if key not in got and f <= zip_date:
                        fl, pe, pt = key
                        add("drift.missing", sym, field=fl, period_end=pe, period_type=pt,
                            expected=v, expected_filed=f, expected_tag=tag)
        print(f"[drift] batch {b + 1}/{BATCHES}: {len(F):,} findings so far", flush=True)


# --- identities and magnitudes ---------------------------------------------

def _wide(since: str, fields: tuple[str, ...], where: str) -> str:
    cols = ",\n".join(f"  anyIfOrNull(v, field = '{f}') AS {f}" for f in fields)
    return (f"SELECT symbol, period_end, period_type,\n{cols}\n"
            f"FROM ({_served(since, where)}) GROUP BY symbol, period_end, period_type")


def check_identities(ch, since: str) -> None:
    fields = ("revenue", "cost_of_revenue", "gross_profit", "total_assets", "total_liabilities",
              "stockholders_equity", "minority_interest", "net_income", "net_income_to_common",
              "eps_diluted", "shares_diluted", "operating_cash_flow")
    for b in range(BATCHES):
        w = _wide(since, fields, f"cik % {BATCHES} = {b}")
        q = f"""
        WITH w AS ({w})
        SELECT symbol, toString(period_end), period_type, revenue, cost_of_revenue, gross_profit,
               total_assets, total_liabilities, stockholders_equity, minority_interest,
               net_income, net_income_to_common, eps_diluted, shares_diluted
        FROM w"""
        rows = ch.query(q).result_rows
        for (sym, pe, pt, rev, cogs, gp, ta, tl, eq, mi, ni, nic, eps, sh) in rows:
            if None not in (rev, cogs, gp) and rev > 0 and abs(rev - cogs - gp) > 0.02 * rev:
                add("identity.gross_profit", sym, period_end=pe, period_type=pt,
                    revenue=rev, cost_of_revenue=cogs, gross_profit=gp)
            if None not in (ta, tl, eq) and ta > 0:
                gap = ta - tl - eq - (mi or 0.0)
                # Mezzanine equity (redeemable preferred, NCI) sits between the
                # two and is not tagged uniformly: only a gap over 10% is a
                # finding, and equity may already include minority interest.
                if abs(gap) > 0.10 * ta and abs(ta - tl - eq) > 0.10 * ta:
                    add("identity.balance_sheet", sym, period_end=pe, period_type=pt,
                        total_assets=ta, total_liabilities=tl, equity=eq, gap=gap)
            base = nic if nic is not None else ni
            if None not in (base, eps, sh) and sh > 0 and abs(base) > 1e6:
                implied = base / sh
                if abs(implied - eps) > max(0.05, 0.25 * abs(implied)):
                    add("identity.eps", sym, period_end=pe, period_type=pt, eps_diluted=eps,
                        implied=round(implied, 4), net_income=base, shares_diluted=sh)
            if rev is not None and rev < 0:
                add("magnitude.negative_revenue", sym, period_end=pe, period_type=pt, revenue=rev)
        print(f"[identity] batch {b + 1}/{BATCHES}: {len(F):,} findings so far", flush=True)


def check_quarters(ch, since: str) -> None:
    """Four quarters inside a fiscal year sum to the year."""
    for field in ("revenue", "net_income", "operating_cash_flow"):
        q = f"""
        WITH s AS ({_served(since, f"field = '{field}'")})
        SELECT y.symbol, toString(y.period_end), y.v,
               sum(q.v), count(), groupArray(toString(q.period_end))
        FROM (SELECT * FROM s WHERE period_type = 'annual') AS y
        INNER JOIN (SELECT * FROM s WHERE period_type = 'quarterly') AS q
          ON q.symbol = y.symbol
        WHERE q.period_end > y.period_end - 360 AND q.period_end <= y.period_end
        GROUP BY y.symbol, y.period_end, y.v
        HAVING count() = 4"""
        for sym, pe, yv, qsum, _, qs in ch.query(q).result_rows:
            if abs(yv - qsum) > max(1e5, 0.01 * abs(yv)):
                add("identity.quarters_sum", sym, field=field, period_end=pe, annual=yv,
                    quarters_sum=qsum, quarters=",".join(sorted(qs)))
        print(f"[identity] quarters vs year for {field}: {len(F):,} findings so far", flush=True)

    quarterly = "field IN ('revenue', 'shares_diluted') AND period_type = 'quarterly'"
    q = f"""
    WITH s AS ({_served(since, quarterly)})
    SELECT symbol, field, toString(period_end), v, prev, nxt FROM (
      SELECT symbol, field, period_end, v,
        lagInFrame(v) OVER w AS prev, leadInFrame(v) OVER w AS nxt
      FROM s WINDOW w AS (PARTITION BY symbol, field ORDER BY period_end
                          ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING))
    WHERE prev > 0 AND nxt > 0 AND v > 0
      AND (v > 20 * greatest(prev, nxt) OR v * 20 < least(prev, nxt))"""
    for sym, field, pe, v, prev, nxt in ch.query(q).result_rows:
        add("magnitude.quarter_outlier", sym, field=field, period_end=pe, value=v,
            prev=prev, next=nxt)


# --- coverage ---------------------------------------------------------------

def _latest_periodic(zip_path: str) -> dict[int, str]:
    """CIK -> latest filing date of a periodic report in companyfacts."""
    from src.ingest.edgar import PERIODIC_FORMS
    out: dict[int, str] = {}
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if not name.startswith("CIK"):
                continue
            cf = json.loads(z.read(name))
            best = ""
            for tax in (cf.get("facts") or {}).values():
                for concept in tax.values():
                    for pts in (concept.get("units") or {}).values():
                        for p in pts:
                            if p.get("form") in PERIODIC_FORMS and p.get("filed", "") > best:
                                best = p["filed"]
            if best:
                out[int(name[3:13])] = best
    return out


def check_coverage(ch, zip_path: str, app_db: str | None, zip_date: str) -> None:
    from src.db import pg
    with pg.connect() as conn:
        symbols = {s["ticker"].upper(): int(s["cik"]) for s in pg.all_symbols(conn)}
    covered = {r[0] for r in ch.query(
        "SELECT DISTINCT symbol FROM financials_std WHERE field IN ('revenue', 'net_income')"
    ).result_rows}
    latest_ours = dict(ch.query(
        "SELECT cik, toString(max(first_filed)) FROM financials_std "
        "WHERE position(tag, ':') = 0 GROUP BY cik").result_rows)
    print("[coverage] reading the latest periodic filing per company from the archive", flush=True)
    latest_sec = _latest_periodic(zip_path)
    for cik, sec in latest_sec.items():
        ours = latest_ours.get(cik)
        if ours and sec > ours and sec <= zip_date:
            syms = [s for s, c in symbols.items() if c == cik]
            add("coverage.behind_sec", syms[0] if syms else None, cik=cik,
                sec_latest=sec, ours_latest=ours)
    if not app_db:
        return
    app = [r[0] for r in sqlite3.connect(app_db).execute(
        "SELECT symbol FROM stocks WHERE is_active = 1 AND asset_type = 'Stock'")]
    for sym in app:
        if sym in covered:
            continue
        cik = symbols.get(sym.upper())
        if cik is None:
            reason = "no_cik"                  # not mapped to an SEC filer
        elif cik in latest_sec:
            reason = "files_but_not_loaded"    # the SEC has statements we do not
        else:
            reason = "no_periodic_facts"       # a filer with no 10-K/10-Q/20-F facts
        add(f"coverage.app_stock_{reason}", sym, cik=cik)


# --- metrics ----------------------------------------------------------------

def check_metrics(ch) -> None:
    fm = ", ".join(f"'{m}'" for m in FILING_METRICS)
    q = f"""
    WITH latest AS (
      SELECT symbol, max(period_end) AS pe FROM financials_std
      WHERE period_type = 'quarterly' AND field = 'revenue' GROUP BY symbol)
    SELECT m.symbol, m.metric, toString(max(m.dt)), toString(any(l.pe))
    FROM metric_values AS m INNER JOIN latest AS l ON l.symbol = m.symbol
    WHERE m.metric IN ({fm}) AND m.period_type IN ('quarterly', 'ttm')
    GROUP BY m.symbol, m.metric
    HAVING max(m.dt) < any(l.pe) - 100"""
    for sym, metric, dt, pe in ch.query(q).result_rows:
        add("metric.stale_fundamental", sym, metric=metric, metric_latest=dt, statements_latest=pe)
    pm = ", ".join(f"'{m}'" for m in PRICE_METRICS)
    q = f"""
    WITH last AS (SELECT symbol, metric, max(dt) AS last_dt
                  FROM metric_values WHERE metric IN ({pm}) GROUP BY symbol, metric),
         top AS (SELECT symbol, max(last_dt) AS mc_dt FROM last WHERE metric = 'market_cap'
                 GROUP BY symbol)
    SELECT l.symbol, l.metric, toString(l.last_dt), toString(t.mc_dt)
    FROM last AS l INNER JOIN top AS t ON t.symbol = l.symbol
    WHERE l.metric != 'market_cap' AND l.last_dt < t.mc_dt - 120"""
    for sym, metric, dt, mc_dt in ch.query(q).result_rows:
        add("metric.stale_valuation", sym, metric=metric, metric_latest=dt, market_cap_latest=mc_dt)
    q = """
    SELECT s.symbol FROM (
      SELECT symbol, argMax(ttm_revenue, filed) AS rev, argMax(ttm_ebitda, filed) AS ebitda
      FROM fundamentals_snapshot GROUP BY symbol HAVING rev > 0) AS s
    LEFT JOIN (SELECT DISTINCT symbol FROM metric_values
               WHERE metric = 'ev_revenue' AND dt >= today() - 120) AS e ON e.symbol = s.symbol
    INNER JOIN (SELECT DISTINCT symbol FROM metric_values
               WHERE metric = 'market_cap' AND dt >= today() - 120) AS m ON m.symbol = s.symbol
    WHERE e.symbol = ''"""
    for (sym,) in ch.query(q).result_rows:
        add("metric.ev_missing", sym)


# --- prices and the app -----------------------------------------------------

def check_prices_and_app(ch, app_db: str | None) -> None:
    last = ch.query("SELECT max(dt) FROM eod_bars").result_rows[0][0]
    stale = ch.query(f"""
        SELECT symbol, toString(max(dt)) FROM eod_bars WHERE dt >= '{last - timedelta(days=60)}'
        GROUP BY symbol HAVING max(dt) < '{last - timedelta(days=5)}'""").result_rows
    for sym, dt in stale:
        add("price.findata_stale", sym, latest=dt, market_latest=last)
    if not app_db:
        return
    db = sqlite3.connect(app_db)
    day = str(last)
    app_close = dict(db.execute(
        "SELECT symbol, close FROM daily_prices WHERE date = ?", (day,)).fetchall())
    fd = ch.query(f"SELECT symbol, argMax(close, ingested_at) FROM eod_bars "
                  f"WHERE dt = '{day}' GROUP BY symbol").result_rows
    for sym, close in fd:
        a = app_close.get(sym)
        if a and close and abs(a - close) > 0.05 * max(a, close):
            add("price.mismatch", sym, date=day, findata=close, app=a, ratio=round(a / close, 3))
    for sym, latest in db.execute("""
        SELECT s.symbol, max(p.date) FROM stocks s LEFT JOIN daily_prices p ON p.symbol = s.symbol
        WHERE s.is_active = 1 AND s.asset_type = 'Stock' GROUP BY s.symbol""").fetchall():
        if latest is None or latest < str(last - timedelta(days=5)):
            add("price.app_stale", sym, latest=latest, market_latest=last)
    for sym, fv, up, reliable, payload in db.execute(
            "SELECT symbol, fair_value, upside_pct, reliable, payload FROM fair_values"):
        if up is None:
            continue
        if up > 200 or up < -75:
            try:
                p = json.loads(payload)
            except (TypeError, ValueError):
                p = {}
            g = ((p.get("detail") or {}).get("implied") or {}).get("model_growth")
            add("app.fair_value_extreme", sym, fair_value=fv, upside_pct=up, reliable=reliable,
                price=p.get("current_price"), model_version=p.get("model_version"),
                model_growth=g)


# --- report -----------------------------------------------------------------

def summarize(out_dir: str, started: float) -> None:
    import polars as pl
    if not F:
        print("no findings")
        return
    df = pl.DataFrame(F, infer_schema_length=None)
    df.write_parquet(os.path.join(out_dir, "findings.parquet"))
    lines = [f"# Accuracy audit — {date.today()}", "",
             f"{len(df):,} findings in {time.time() - started:.0f}s.", "",
             "| check | findings | symbols |", "|---|---:|---:|"]
    by = (df.group_by("check").agg(pl.len().alias("n"), pl.col("symbol").n_unique().alias("syms"))
          .sort("n", descending=True))
    for r in by.iter_rows(named=True):
        lines.append(f"| {r['check']} | {r['n']:,} | {r['syms']:,} |")
    if "field" in df.columns:
        lines += ["", "## By field (drift and identities)", "",
                  "| check | field | findings | symbols |", "|---|---|---:|---:|"]
        bf = (df.filter(pl.col("field").is_not_null())
              .group_by("check", "field")
              .agg(pl.len().alias("n"), pl.col("symbol").n_unique().alias("s"))
              .sort("n", descending=True).head(60))
        for r in bf.iter_rows(named=True):
            lines.append(f"| {r['check']} | {r['field']} | {r['n']:,} | {r['s']:,} |")
    lines += ["", "## Examples", ""]
    for chk in by["check"].to_list():
        lines.append(f"### {chk}")
        ex = df.filter(pl.col("check") == chk)
        if "field" in ex.columns and ex["field"].null_count() < len(ex):
            ex = ex.sort(pl.col("field").is_in(list(CORE)), descending=True)
        for row in ex.head(8).iter_rows(named=True):
            lines.append("- " + ", ".join(f"{k}={v}" for k, v in row.items()
                                          if v is not None and k != "check"))
        lines.append("")
    with open(os.path.join(out_dir, "summary.md"), "w") as fh:
        fh.write("\n".join(lines))
    print("\n".join(lines[:40]))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/audit")
    ap.add_argument("--only", default="drift,identity,coverage,metric,price")
    ap.add_argument("--app-db", default=None)
    ap.add_argument("--since", default="2021-01-01")
    ap.add_argument("--zip", default=os.path.join(os.environ.get("DATA_DIR", "./data"),
                                                  "bulk", "companyfacts.zip"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    only = set(a.only.split(","))
    started = time.time()
    zip_date = date.fromtimestamp(os.path.getmtime(a.zip)).isoformat()
    print(f"[audit] companyfacts archive of {zip_date}", flush=True)
    ch = _ch()
    if "identity" in only:
        check_identities(ch, a.since)
        check_quarters(ch, a.since)
    if "metric" in only:
        check_metrics(ch)
    if "price" in only:
        check_prices_and_app(ch, a.app_db)
    if "coverage" in only:
        check_coverage(ch, a.zip, a.app_db, zip_date)
    if "drift" in only:
        check_drift(ch, a.zip, a.since, zip_date)
    summarize(a.out, started)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

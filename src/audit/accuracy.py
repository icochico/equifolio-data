"""Weekly accuracy audit of every company findata serves, against the SEC.

Where the data-quality report (`api/quality.py`) flags absurd metric values,
this asks whether the figures are the company's: what readers are served is
compared with the current normalizer replayed on SEC companyfacts, and every
accounting-identity failure is checked against the filer's own figures before
it counts. A defect class therefore shows up as a number across the universe —
DOCS, FLNC, CRBS and SPCX were each a platform-wide bug found on one symbol —
and a week-on-week rise in a number is the alert.

Checks (finding `check` ids):

  drift.missing      the current normalizer yields a figure we do not serve
  drift.value        we serve a different value for the same filing
  drift.superseding  a stale row outranks the true one (filed later)
  drift.extra        we serve a figure the current normalizer would not produce
                     (rows read from a filing companyfacts lacks are skipped)
  identity.*         an identity fails AND one of our fields differs from the
                     filer's own figure (the field is named); failures the
                     filing itself has are not findings
  magnitude.*        a quarter 20x off its neighbours, negative revenue
  coverage.behind_sec  companyfacts has a newer periodic filing than we do
  metric.*           fundamental metrics that stopped updating; EV missing
                     where its inputs exist
  price.stale        no bar for a symbol in five sessions while others trade

`run()` writes every finding to `audit_findings` (one run per day) and returns
the summary with last run's counts beside it. The weekly job is
`audit:accuracy`; `scripts/audit_accuracy.py` runs it by hand and adds the
app-side checks that need the app's database.
"""
from __future__ import annotations

import io
import json
import os
import time
import zipfile
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta

#: Relative tolerance for "the same figure" (0.5%).
REL_TOL = 0.005
ABS_TOL = {"per_share": 0.011, "shares": 1_000.0, "currency": 1_000.0}
PER_SHARE = {"eps_basic", "eps_diluted"}
SHARES = {"shares_diluted", "shares_outstanding", "shares_basic"}
BATCHES = 16
#: A check that grows by at least this many findings and this share week on
#: week is reported as a regression.
REGRESSION_MIN, REGRESSION_SHARE = 25, 0.10

STATEMENT_FORMS = {f"{b}{a}" for b in ("10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F")
                   for a in ("", "/A")}
#: The filer's own tag for each field an identity is checked on, in order.
SEC_TAGS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
                "RegulatedAndUnregulatedOperatingRevenue"],
    "cost_of_revenue": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold",
                        "CostOfServices"],
    "gross_profit": ["GrossProfit"],
    "eps_diluted": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"],
    "shares_diluted": ["WeightedAverageNumberOfDilutedSharesOutstanding",
                       "WeightedAverageNumberOfShareOutstandingBasicAndDiluted"],
    "net_income": ["NetIncomeLoss"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "total_assets": ["Assets"],
    "total_liabilities": ["Liabilities"],
    "stockholders_equity": ["StockholdersEquity"],
}
INSTANT = {"total_assets", "total_liabilities", "stockholders_equity"}
FILING_METRICS = ("revenue_growth_yoy", "gross_margin", "operating_margin", "net_margin",
                  "fcf_margin", "roe", "roic", "rule_of_40")


def same(a: float, b: float, field: str) -> bool:
    unit = "per_share" if field in PER_SHARE else "shares" if field in SHARES else "currency"
    return abs(a - b) <= ABS_TOL[unit] or abs(a - b) <= REL_TOL * max(abs(a), abs(b))


def served_sql(since: str, where: str = "1") -> str:
    """What every reader is served: the latest-filed value per period."""
    return ("SELECT symbol, any(cik) AS cik_any, field, period_end, period_type,\n"
            "  argMax(value, (filed, ingested_at)) AS v,\n"
            "  argMax(filed, (filed, ingested_at)) AS f,\n"
            "  argMax(tag, (filed, ingested_at)) AS tag\n"
            # A row with no ticker reaches no reader (one company's 315 orphans).
            f"FROM financials_std WHERE period_end >= '{since}' AND symbol != '' AND {where}\n"
            "GROUP BY symbol, field, period_end, period_type")


def _days(p: dict) -> int | None:
    if not p.get("start"):
        return None
    return (date.fromisoformat(p["end"]) - date.fromisoformat(p["start"])).days


def sec_value(cf: dict, field: str, period_end: str, period_type: str) -> float | None:
    """The filer's figure from its latest statement filing (never a proxy)."""
    unit = ("USD/shares" if field in PER_SHARE else "shares" if field in SHARES else "USD")
    gaap = (cf.get("facts") or {}).get("us-gaap", {})
    for tag in SEC_TAGS.get(field, []):
        pts = [p for p in gaap.get(tag, {}).get("units", {}).get(unit, [])
               if p.get("end") == period_end and p.get("form") in STATEMENT_FORMS]
        if field not in INSTANT:
            lo, hi = (80, 100) if period_type == "quarterly" else (350, 380)
            pts = [p for p in pts if (d := _days(p)) is not None and lo <= d <= hi]
        else:
            # The figure from a balance sheet, as the normalizer takes it: an
            # equity roll-forward filed later repeats the date's equity, recast
            # after a merger (ZCAR: -$286.7M a year on, -$23.1M on the
            # quarter's own balance sheet).
            sheets = {a.get("filed") for a in gaap.get("Assets", {}).get("units", {}).get("USD", [])
                      if a.get("end") == period_end}
            pts = [p for p in pts if p.get("filed") in sheets] or pts
        if pts:
            return max(pts, key=lambda p: p["filed"])["val"]
    return None


# --- per company (in a worker) -------------------------------------------------

_ZIP: zipfile.ZipFile | None = None
_FX = None


def _init(zip_path: str, fx) -> None:
    global _ZIP, _FX
    _ZIP, _FX = zipfile.ZipFile(zip_path), fx


def audit_company(task: tuple) -> list[dict]:
    """Drift and verified identities for one company. `task` is
    (cik, since, archive_date, served rows, identity candidates)."""
    cik, since, archive_date, served, candidates = task
    try:
        cf = json.load(io.BytesIO(_ZIP.read(f"CIK{cik:010d}.json")))
    except KeyError:
        return []
    from src.transform import normalize

    expected = {(r["field"], r["period_end"], r["period_type"]): (r["value"], r["filed"], r["tag"])
                for r in normalize.standardize_company(cf, fx=_FX) if r["period_end"] >= since}
    # (period end, filing date) pairs companyfacts holds: a served row with no
    # such pair was read from a filing the archive lacks and cannot be judged.
    pairs = {(p["end"], p.get("filed")) for tax in (cf.get("facts") or {}).values()
             for c in tax.values() for pts in (c.get("units") or {}).values() for p in pts}
    out: list[dict] = []
    by_symbol: dict[str, dict] = defaultdict(dict)
    for sym, field, pe, pt, v, f, tag in served:
        by_symbol[sym][(field, pe, pt)] = (v, f, tag)
    for sym, got in by_symbol.items():
        for (field, pe, pt), (v, f, tag) in got.items():
            if ":" in tag or f > archive_date or (pe, f) not in pairs:
                continue
            if tag == "EntityCommonStockSharesOutstanding":
                continue                      # a cover-page count, not a statement figure
            want = expected.get((field, pe, pt))
            if want is None:
                out.append(_f("drift.extra", sym, field, pe, period_type=pt, served=v, filed=f,
                              tag=tag))
            elif not same(v, want[0], field):
                kind = "drift.superseding" if f > want[1] else "drift.value"
                out.append(_f(kind, sym, field, pe, period_type=pt, served=v, filed=f, tag=tag,
                              expected=want[0], expected_filed=want[1], expected_tag=want[2]))
        for (field, pe, pt), (v, f, tag) in expected.items():
            if (field, pe, pt) not in got and f <= archive_date:
                out.append(_f("drift.missing", sym, field, pe, period_type=pt, expected=v,
                              filed=f, tag=tag))
    for c in candidates:
        verdict = _verify(cf, c)
        if verdict:
            out.append(_f(c["check"], c["symbol"], verdict, c["period_end"],
                          **{k: v for k, v in c.items()
                             if k not in ("check", "symbol", "period_end", "field")}))
    return out


def _verify(cf: dict, c: dict) -> str | None:
    """The fields of ours that differ from the filer's own, '+'-joined; None
    when the filer's figures fail the identity too (or cannot be read)."""
    pt, pe = c["period_type"], c["period_end"]
    if c["check"] == "identity.quarters_sum":
        year = sec_value(cf, c["field"], pe, "annual")
        if year is not None and not same(c["annual"], year, c["field"]):
            return f"{c['field']}:annual"
        bad = [q for q, v in c["quarters"]
               if (sv := sec_value(cf, c["field"], q, "quarterly")) is not None
               and not same(v, sv, c["field"])]
        return f"{c['field']}:quarter" if bad else None
    diff = [k for k in c["ours"]
            if (sv := sec_value(cf, k, pe, pt)) is not None and not same(c["ours"][k], sv, k)]
    return "+".join(sorted(diff)) or None


def _f(check: str, symbol: str, field: str, period_end: str, **detail) -> dict:
    return {"check": check, "symbol": symbol, "field": field or "", "period_end": period_end or "",
            "detail": json.dumps(detail, default=str)}


# --- universe (in the parent) --------------------------------------------------

def identity_candidates(ch, since: str, where: str) -> dict[int, list[dict]]:
    """Identity failures on the served data, by CIK, to be verified per company."""
    fields = ("revenue", "cost_of_revenue", "gross_profit", "total_assets", "total_liabilities",
              "stockholders_equity", "minority_interest", "net_income", "net_income_to_common",
              "eps_diluted", "shares_diluted")
    cols = ",\n".join(f"  anyIfOrNull(v, field = '{f}') AS {f}" for f in fields)
    q = (f"SELECT any(cik_any), symbol, toString(period_end), period_type,\n{cols}\n"
         f"FROM ({served_sql(since, where)}) GROUP BY symbol, period_end, period_type")
    out: dict[int, list[dict]] = defaultdict(list)
    rows = ch.query(q).result_rows
    for (cik, sym, pe, pt, rev, cogs, gp, ta, tl, eq, mi, ni, nic, eps, sh) in rows:
        base = {"symbol": sym, "period_end": pe, "period_type": pt}
        if None not in (rev, cogs, gp) and rev > 0 and abs(rev - cogs - gp) > 0.02 * rev:
            out[cik].append({**base, "check": "identity.gross_profit",
                             "ours": {"revenue": rev, "cost_of_revenue": cogs, "gross_profit": gp}})
        if None not in (ta, tl, eq) and ta > 0 and abs(ta - tl - eq) > 0.10 * ta \
                and abs(ta - tl - eq - (mi or 0.0)) > 0.10 * ta:
            out[cik].append({**base, "check": "identity.balance_sheet",
                             "ours": {"total_assets": ta, "total_liabilities": tl,
                                      "stockholders_equity": eq}})
        income = nic if nic is not None else ni
        if None not in (income, eps, sh) and sh > 0 and abs(income) > 1e6 \
                and abs(income / sh - eps) > max(0.05, 0.25 * abs(income / sh)):
            out[cik].append({**base, "check": "identity.eps",
                             "ours": {"eps_diluted": eps, "shares_diluted": sh}})
    for field in ("revenue", "net_income", "operating_cash_flow"):
        q = f"""
        WITH s AS ({served_sql(since, f"field = '{field}' AND {where}")})
        SELECT any(y.cik_any), y.symbol, toString(y.period_end), y.v,
               groupArray((toString(q.period_end), q.v)), sum(q.v), count()
        FROM (SELECT * FROM s WHERE period_type = 'annual') AS y
        INNER JOIN (SELECT * FROM s WHERE period_type = 'quarterly') AS q ON q.symbol = y.symbol
        WHERE q.period_end > y.period_end - 360 AND q.period_end <= y.period_end
        GROUP BY y.symbol, y.period_end, y.v HAVING count() = 4"""
        for cik, sym, pe, yv, quarters, qsum, _ in ch.query(q).result_rows:
            if abs(yv - qsum) > max(1e5, 0.01 * abs(yv)):
                out[cik].append({"check": "identity.quarters_sum", "symbol": sym,
                                 "period_end": pe, "period_type": "annual", "field": field,
                                 "annual": yv, "quarters": list(quarters)})
    return out


def sql_checks(ch, since: str) -> list[dict]:
    """The checks that need no SEC data: magnitudes, metrics, prices."""
    out: list[dict] = []
    for sym, pe, v in ch.query(f"""
            SELECT symbol, toString(period_end), v FROM ({served_sql(since, "field = 'revenue'")})
            WHERE v < 0""").result_rows:
        out.append(_f("magnitude.negative_revenue", sym, "revenue", pe, value=v))
    quarterly = "field IN ('revenue', 'shares_diluted') AND period_type = 'quarterly'"
    for sym, field, pe, v, prev, nxt in ch.query(f"""
            SELECT symbol, field, toString(period_end), v, prev, nxt FROM (
              SELECT symbol, field, period_end, v,
                lagInFrame(v) OVER w AS prev, leadInFrame(v) OVER w AS nxt
              FROM ({served_sql(since, quarterly)})
              WINDOW w AS (PARTITION BY symbol, field ORDER BY period_end
                           ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING))
            WHERE prev > 0 AND nxt > 0 AND v > 0
              AND (v > 20 * greatest(prev, nxt) OR v * 20 < least(prev, nxt))""").result_rows:
        out.append(_f("magnitude.quarter_outlier", sym, field, pe, value=v, prev=prev, next=nxt))
    fm = ", ".join(f"'{m}'" for m in FILING_METRICS)
    for sym, metric, dt, pe in ch.query(f"""
            WITH latest AS (SELECT symbol, max(period_end) AS pe FROM financials_std
                            WHERE period_type = 'quarterly' AND field = 'revenue' GROUP BY symbol)
            SELECT m.symbol, m.metric, toString(max(m.dt)), toString(any(l.pe))
            FROM metric_values AS m INNER JOIN latest AS l ON l.symbol = m.symbol
            WHERE m.metric IN ({fm}) AND m.period_type IN ('quarterly', 'ttm')
              AND l.pe >= today() - 200
            GROUP BY m.symbol, m.metric HAVING max(m.dt) < any(l.pe) - 100""").result_rows:
        out.append(_f("metric.stale_fundamental", sym, metric, pe, metric_latest=dt))
    for (sym,) in ch.query("""
            SELECT s.symbol FROM (
              SELECT symbol, argMax(ttm_revenue, filed) AS rev FROM fundamentals_snapshot
              GROUP BY symbol HAVING rev > 0) AS s
            -- Enterprise value itself: EV/revenue is dropped by its plausibility
            -- range for a near pre-revenue company ($50K of revenue), by design.
            LEFT JOIN (SELECT DISTINCT symbol FROM metric_values
                       WHERE metric = 'enterprise_value' AND dt >= today() - 120) AS e
              ON e.symbol = s.symbol
            INNER JOIN (SELECT DISTINCT symbol FROM metric_values
                       WHERE metric = 'market_cap' AND dt >= today() - 120) AS m
              ON m.symbol = s.symbol
            WHERE e.symbol = ''""").result_rows:
        out.append(_f("metric.ev_missing", sym, "enterprise_value", ""))
    last = ch.query("SELECT max(dt) FROM eod_bars").result_rows[0][0]
    for sym, dt in ch.query(f"""
            SELECT symbol, toString(max(dt)) FROM eod_bars WHERE dt >= '{last - timedelta(days=60)}'
            GROUP BY symbol HAVING max(dt) < '{last - timedelta(days=7)}'""").result_rows:
        out.append(_f("price.stale", sym, "close", dt, market_latest=str(last)))
    return out


def behind_sec(ch, zf: zipfile.ZipFile, archive_date: str) -> list[dict]:
    """Companies whose latest periodic filing in companyfacts is newer than ours."""
    # The latest filing date we hold, not the latest first-filed period: an
    # amendment restating old periods is held without moving the latter, and
    # read as "behind" it made up most of the first run's 44.
    ours = dict(ch.query("SELECT cik, toString(max(filed)) FROM financials_std "
                         "WHERE position(tag, ':') = 0 GROUP BY cik").result_rows)
    syms = dict(ch.query("SELECT cik, any(symbol) FROM financials_std GROUP BY cik").result_rows)
    out = []
    for cik, mine in ours.items():
        try:
            cf = json.loads(zf.read(f"CIK{int(cik):010d}.json"))
        except KeyError:
            continue
        # Statement facts only: a cover-page amendment (10-K/A, 20-F/A carrying
        # nothing but dei facts) has no figures to be behind on — all four
        # cases the first run sampled were exactly that.
        sec = max((p.get("filed", "") for name, tax in (cf.get("facts") or {}).items()
                   if name != "dei"
                   for c in tax.values() for pts in (c.get("units") or {}).values() for p in pts
                   if p.get("form") in STATEMENT_FORMS), default="")
        if sec > mine and sec <= archive_date:
            out.append(_f("coverage.behind_sec", syms.get(cik, ""), "", "",
                          sec_latest=sec, ours_latest=mine))
    return out


def run(ch, zip_path: str, *, since: str = "2021-01-01", as_of: date | None = None,
        workers: int | None = None, store: bool = True) -> dict:
    """Run every check over the universe; store the findings; return the summary."""
    from src.transform.fx import load_from_clickhouse

    started = time.time()
    as_of = as_of or date.today()
    archive_date = date.fromtimestamp(os.path.getmtime(zip_path)).isoformat()
    fx = load_from_clickhouse(ch)
    findings = sql_checks(ch, since)
    workers = workers or max(2, (os.cpu_count() or 4) - 2)
    with ProcessPoolExecutor(max_workers=workers, initializer=_init,
                             initargs=(zip_path, fx)) as pool:
        for b in range(BATCHES):
            where = f"cik % {BATCHES} = {b}"
            served: dict[int, list[tuple]] = defaultdict(list)
            rows = ch.query(served_sql(since, where)).result_rows
            for sym, cik, field, pe, pt, v, f, tag in rows:
                served[cik].append((sym, field, str(pe), pt, v, str(f), tag))
            cands = identity_candidates(ch, since, where)
            tasks = [(cik, since, archive_date, rows, cands.get(cik, []))
                     for cik, rows in served.items() if cik]
            for res in pool.map(audit_company, tasks, chunksize=8):
                findings += res
            print(f"[audit] batch {b + 1}/{BATCHES}: {len(findings):,} findings", flush=True)
    with zipfile.ZipFile(zip_path) as zf:
        findings += behind_sec(ch, zf, archive_date)
    if store:
        # Synchronous, so a same-day rerun never shows its rows beside the old ones.
        ch.command(f"ALTER TABLE audit_findings DELETE WHERE run_date = '{as_of}'",
                   settings={"mutations_sync": 1})
        out = [(as_of, x["check"], x["field"], x["symbol"], x["period_end"], x["detail"])
               for x in findings]
        cols = ["run_date", "check_id", "field", "symbol", "period_end", "detail"]
        for i in range(0, len(out), 50_000):
            ch.insert("audit_findings", out[i:i + 50_000], column_names=cols)
    summary = summarize(findings, previous_counts(ch, as_of) if store else {})
    return {"run_date": str(as_of), "archive_date": archive_date,
            "seconds": round(time.time() - started), "findings": len(findings), **summary}


def previous_counts(ch, as_of: date) -> dict[str, int]:
    """check -> findings in the most recent earlier run."""
    rows = ch.query(f"""
        SELECT check_id, count() FROM audit_findings
        WHERE run_date = (SELECT max(run_date) FROM audit_findings WHERE run_date < '{as_of}')
        GROUP BY check_id""").result_rows
    return dict(rows)


def summarize(findings: list[dict], previous: dict[str, int]) -> dict:
    """Counts per check beside last run's, and the checks that regressed."""
    counts: dict[str, int] = defaultdict(int)
    symbols: dict[str, set] = defaultdict(set)
    for x in findings:
        counts[x["check"]] += 1
        symbols[x["check"]].add(x["symbol"])
    checks = sorted(({"check": c, "findings": n, "symbols": len(symbols[c]),
                      "previous": previous.get(c)} for c, n in counts.items()),
                    key=lambda r: -r["findings"])
    return {"checks": checks, "regressions": regressions(counts, previous)}


def regressions(counts: dict[str, int], previous: dict[str, int]) -> list[dict]:
    """Checks that grew by at least REGRESSION_MIN findings and REGRESSION_SHARE.
    Nothing regresses on a first run: there is no baseline to grow from."""
    if not previous:
        return []
    out = []
    for check, n in counts.items():
        before = previous.get(check, 0)
        if n - before >= REGRESSION_MIN and n >= before * (1 + REGRESSION_SHARE):
            out.append({"check": check, "findings": n, "previous": before})
    return sorted(out, key=lambda r: r["previous"] - r["findings"])


def format_report(result: dict) -> str:
    """One message for the alert webhook and the job log."""
    lines = [f"findata accuracy audit {result['run_date']}: {result['findings']:,} findings"]
    if result["regressions"]:
        lines.append("Regressed since the last run:")
        lines += [f"  {r['check']}: {r['previous']:,} -> {r['findings']:,}"
                  for r in result["regressions"]]
    else:
        lines.append("No check regressed since the last run.")
    return "\n".join(lines)

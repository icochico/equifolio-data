"""Audit what findata holds for a set of symbols against the SEC and the calendar.

    python scripts/audit_symbols.py AAPL,MSFT,...     # prints a table, writes JSON
    python scripts/audit_symbols.py --file symbols.txt --out audit.json

For each symbol, the latest date findata holds in every dataset that should
carry it, and the verdict against a reference:

* statements — the latest periodic report (10-Q/10-K/20-F/40-F) the SEC's own
  filing index lists for the company, not a fixed age: a quarter is missing
  only if the company has filed it.
* 8-K events and Form 4s — the latest of each in the same index.
* prices, analytics, metrics — the last trading day.
* 13F holdings — the last quarter whose 45-day filing window has closed.
* short interest — FINRA's twice-monthly settlement schedule.

A check that cannot apply (no 8-K ever filed, an ETF with no statements) is
reported as n/a, not as a failure. The point is a list of real gaps.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, timedelta

PERIODIC = ("10-Q", "10-K", "20-F", "40-F", "10-Q/A", "10-K/A")


def _client():
    import clickhouse_connect as cc
    return cc.get_client(host=os.environ.get("AUDIT_CH_HOST", "localhost"),
                         port=int(os.environ.get("CLICKHOUSE_PORT", 8123)),
                         username=os.environ["CLICKHOUSE_USER"],
                         password=os.environ["CLICKHOUSE_PASSWORD"],
                         database=os.environ["CLICKHOUSE_DB"])


def last_trading_day(today: date) -> date:
    """The latest weekday strictly before today (EOD lands after the close)."""
    d = today - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def last_13f_quarter(today: date) -> date:
    """The latest quarter end whose 45-day 13F window has closed."""
    q = date(today.year, ((today.month - 1) // 3) * 3 + 1, 1) - timedelta(days=1)
    while (today - q).days < 46:
        q = date(q.year, ((q.month - 1) // 3) * 3 + 1, 1) - timedelta(days=1)
    return q


def _latest(ch, sql: str, sym: str):
    rows = ch.query(sql, parameters={"s": sym}).result_rows
    return rows[0][0] if rows and rows[0][0] not in (None, date(1970, 1, 1)) else None


def sec_reference(cik: int) -> dict:
    """Latest periodic report, 8-K and Form 4 in the SEC's filing index."""
    from src.ingest import sec
    r = sec.submissions(str(cik)).get("filings", {}).get("recent", {})
    out = {"periodic": None, "periodic_period": None, "periodic_form": None, "eightk": None, "form4": None}
    for form, filed, period in zip(r.get("form", []), r.get("filingDate", []), r.get("reportDate", [])):
        if form in PERIODIC and out["periodic"] is None:
            out.update(periodic=filed, periodic_period=period, periodic_form=form)
        if form == "8-K" and out["eightk"] is None:
            out["eightk"] = filed
        if form == "4" and out["form4"] is None:
            out["form4"] = filed
    return out


def audit(symbols: list[str], today: date | None = None) -> list[dict]:
    today = today or date.today()
    ltd = last_trading_day(today)
    q13f = last_13f_quarter(today)
    ch = _client()
    # Trading days of the last month, and how many symbols each has. A day
    # most of the market lacks is a vendor hole (reported once); a day the
    # market has and a symbol lacks is that symbol's gap.
    cov = dict(ch.query("SELECT dt, uniqExact(symbol) FROM eod_bars WHERE dt >= today() - 35 "
                        "AND dt < today() GROUP BY dt").result_rows)
    typical = sorted(cov.values())[len(cov) // 2] if cov else 0
    market_days = sorted(d for d, n in cov.items() if n >= typical * 0.5)
    vendor_holes = sorted(d for d, n in cov.items() if n < typical * 0.5)
    rows = []
    for sym in symbols:
        prof = ch.query("SELECT cik, sic, name FROM company_profiles FINAL WHERE symbol = %(s)s LIMIT 1",
                        parameters={"s": sym}).result_rows
        cik, sic, name = prof[0] if prof else (None, None, None)
        is_fund = not sic  # funds and ETFs carry no SIC in the submissions profile
        r = {"symbol": sym, "name": name, "cik": cik, "sic": sic, "fund": is_fund}
        r["eod"] = _latest(ch, "SELECT max(dt) FROM eod_bars WHERE symbol = %(s)s", sym)
        have = {x[0] for x in ch.query("SELECT DISTINCT dt FROM eod_bars WHERE symbol = %(s)s "
                                       "AND dt >= today() - 35", parameters={"s": sym}).result_rows}
        r["eod_gaps"] = [str(d) for d in market_days if d not in have and (r["eod"] or date.min) > d]
        r["price_analytics"] = _latest(ch, "SELECT max(dt) FROM price_analytics WHERE symbol = %(s)s", sym)
        r["market_cap"] = _latest(ch, "SELECT max(dt) FROM metric_values WHERE metric='market_cap' AND symbol = %(s)s", sym)
        r["statements_period"] = _latest(ch, "SELECT max(period_end) FROM financials_std WHERE symbol = %(s)s AND statement='income'", sym)
        r["statements_filed"] = _latest(ch, "SELECT max(first_filed) FROM financials_std WHERE symbol = %(s)s", sym)
        r["eightk"] = _latest(ch, "SELECT max(filed) FROM eightk_events WHERE symbol = %(s)s", sym)
        r["form4"] = _latest(ch, "SELECT max(filed) FROM insider_transactions WHERE symbol = %(s)s", sym)
        r["holders_13f"] = _latest(ch, "SELECT max(period_end) FROM institutional_holdings WHERE symbol = %(s)s", sym)
        r["short_interest"] = _latest(ch, "SELECT max(settlement_date) FROM short_interest WHERE symbol = %(s)s", sym)
        r["ftd"] = _latest(ch, "SELECT max(settlement_date) FROM fails_to_deliver WHERE symbol = %(s)s", sym)
        r["etf_holdings"] = _latest(ch, "SELECT max(period_end) FROM etf_holdings WHERE fund_series_id IN "
                                        "(SELECT series_id FROM fund_tickers WHERE ticker = %(s)s)", sym) if is_fund else None
        ref = sec_reference(cik) if cik else {}
        r["sec"] = ref

        issues = []
        def gap(field, expected, label):
            got = r.get(field)
            if expected and (got is None or got < expected):
                issues.append(f"{label}: have {got}, expected {expected}")
        gap("eod", ltd, "prices")
        if r["eod_gaps"]:
            issues.append(f"price gaps on days the market has: {', '.join(r['eod_gaps'])}")
        gap("price_analytics", ltd, "price analytics")
        if not is_fund:
            if ref.get("periodic"):
                exp = date.fromisoformat(ref["periodic"])
                got = r["statements_filed"]
                if got is None or got < exp:
                    issues.append(f"statements: latest filed {got}, SEC has {ref['periodic_form']} filed {exp} "
                                  f"for {ref['periodic_period']}")
            if ref.get("eightk"):
                gap("eightk", date.fromisoformat(ref["eightk"]), "8-K events")
            if ref.get("form4"):
                gap("form4", date.fromisoformat(ref["form4"]), "Form 4")
            gap("market_cap", None, "market cap")
            if r["market_cap"] is None:
                issues.append("market cap: none")
        gap("holders_13f", q13f, "13F holders")
        if is_fund and r["etf_holdings"] is None:
            issues.append("ETF holdings: none")
        r["issues"] = issues
        rows.append(r)
    if vendor_holes:
        print(f"vendor-wide price holes (under half the usual symbols): {', '.join(map(str, vendor_holes))}")
    return rows


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--file" in sys.argv:
        symbols = open(sys.argv[sys.argv.index("--file") + 1]).read().replace("\n", ",").split(",")
    else:
        symbols = args[0].split(",")
    symbols = [s.strip().upper() for s in symbols if s.strip()]
    rows = audit(symbols)
    out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else "audit.json"
    with open(out, "w") as fh:
        json.dump(rows, fh, indent=1, default=str)
    for r in rows:
        flag = "OK " if not r["issues"] else "GAP"
        print(f"{flag} {r['symbol']:6s} {'fund' if r['fund'] else (r['sic'] or ''):5s} "
              f"eod={r['eod']} stmts={r['statements_period']}/{r['statements_filed']} 8k={r['eightk']} "
              f"f4={r['form4']} 13f={r['holders_13f']} si={r['short_interest']} mcap={r['market_cap']}")
        for i in r["issues"]:
            print(f"      - {i}")
    print(f"\n{sum(1 for r in rows if r['issues'])} of {len(rows)} symbols have gaps")
    return 0


if __name__ == "__main__":
    sys.exit(main())

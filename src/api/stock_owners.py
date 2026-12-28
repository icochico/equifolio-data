"""Which of the best-performing managers and of the well-known investors own one
stock, how much of their portfolio it is, and what they did last quarter.

A company is all its listed classes: someone with Alphabet's class C owns
Alphabet, whichever ticker is asked for.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from src.api.investors import CHOOSY, _all, _photos, latest, manager_field, returns_over, spans_of, tidy
from src.investors.roster import roster

BEST = 50
LARGE = 1e9
#: Fewer filers than this, at a price that is not the ticker's: another security.
FEW = 100


def same_company(rows: list[tuple[str, str]], symbol: str) -> list[str]:
    """`symbol` and the company's other share classes, from (symbol, class name)
    of one registrant. A blank-check company's units, warrants and rights are
    filed beside its shares and are not a class of them. Pure."""
    out = [symbol]
    for other, _ in rows:
        a, b = sorted((symbol, other), key=len)
        if other != symbol and not (b.startswith(a) and re.fullmatch(r"-?[A-Z]*[UWR]", b[len(a):])):
            out.append(other)
    return sorted(set(out))


def same_price(filed: float, quote: float) -> bool:
    """Whether a filing's price is the ticker's, a split since then aside. Pure."""
    if filed <= 0 or quote <= 0:
        return False
    r = max(filed, quote) / min(filed, quote)
    return r <= 1.1 or (round(r) >= 2 and abs(r - round(r)) <= 0.03)


def _classes(client, symbol: str) -> list[str]:
    rows = client.query(
        "SELECT symbol, argMax(class_name, as_of) FROM class_shares WHERE cik IN (SELECT cik FROM class_shares WHERE symbol = {s:String}) "
        "GROUP BY symbol", parameters={"s": symbol}).result_rows
    return same_company(rows, symbol)


def _cusips(client, symbols: list[str], period: date) -> list[str]:
    """The securities these tickers stand for in the recent quarters' filings,
    without one that a mistyped number put under the ticker."""
    quote = dict(client.query(
        "SELECT symbol, argMax(close, dt) FROM eod_bars FINAL WHERE symbol IN {s:Array(String)} AND dt <= {p:Date} AND dt > {p:Date} - 8 "
        "AND close > 0 GROUP BY symbol", parameters={"s": symbols, "p": period}).result_rows)
    keep, wrong = set(), set()
    for cusip, symbol, end, px, n in client.query(
            "SELECT toString(cusip), toString(symbol), period_end, px, filers FROM investor_securities "
            "WHERE symbol IN {s:Array(String)} AND period_end > {p:Date} - 200", parameters={"s": symbols, "p": period}).result_rows:
        keep.add(cusip)
        if end == period and n < FEW and symbol in quote and not same_price(px, quote[symbol]):
            wrong.add(cusip)
    return sorted(keep - wrong)


def _stakes(client, managers: dict[int, dict], cusips: list[str]) -> dict[int, dict]:
    """Per manager, by its first number: the stake, its weight and what its last
    filing did with it. Nothing for one who has not held it in either quarter."""
    import polars as pl

    from src.investors.changes import changes

    number = {c: first for first, m in managers.items() for c in m["ciks"]}
    pos = client.query("SELECT holder_cik, period_end, toString(cusip), issuer, shares, value FROM investor_positions "
                       "WHERE holder_cik IN {h:Array(UInt64)} AND cusip IN {c:Array(String)} AND period_end IN {p:Array(Date)}",
                       parameters={"h": list(number), "c": cusips, "p": sorted({d for m in managers.values() for d in m["ends"]})}).result_rows
    # Where a manager reports under two numbers, the larger report is its portfolio.
    two = [c for c, first in number.items() if len(managers[first]["ciks"]) > 1]
    main: dict[tuple, tuple] = {}
    for c, end, total in client.query("SELECT holder_cik, period_end, sum(value) FROM investor_positions WHERE holder_cik IN {h:Array(UInt64)} "
                                      "GROUP BY holder_cik, period_end", parameters={"h": two}).result_rows if two else []:
        main[number[c], end] = max(main.get((number[c], end), (0.0, 0)), (total, c))
    schema = {"holder_cik": pl.Int64, "period_end": pl.Date, "cusip": pl.Utf8, "issuer": pl.Utf8, "shares": pl.Float64, "value": pl.Float64}
    pos = pl.DataFrame([(number[c], end, *r) for c, end, *r in pos if c not in two or main.get((number[c], end), (0, 0))[1] == c],
                       schema=schema, orient="row").with_columns(pl.lit("it").alias("symbol"))
    sec = pl.DataFrame(client.query("SELECT period_end, toString(cusip), px, split, move, toString(basis) FROM investor_securities "
                                    "WHERE cusip IN {c:Array(String)}", parameters={"c": cusips}).result_rows,
                       schema={"period_end": pl.Date, "cusip": pl.Utf8, "px": pl.Float64, "split": pl.Float64, "move": pl.Float64, "basis": pl.Utf8},
                       orient="row")
    out: dict[int, dict] = {}
    for ends in {tuple(m["ends"]) for m in managers.values()}:
        some = pos.filter(pl.col("holder_cik").is_in([c for c, m in managers.items() if tuple(m["ends"]) == ends]))
        cur, end = some.filter(pl.col("period_end") == ends[-1]), sec.filter(pl.col("period_end") == ends[-1])
        prev = some.filter(pl.col("period_end") == ends[0]) if len(ends) > 1 else some.head(0)
        for r in changes(prev, cur, sec.filter(pl.col("period_end") == ends[0]), end).iter_rows(named=True):
            if r["action"] == "gone":
                continue
            total = managers[r["holder_cik"]]["value"]
            known = len(ends) > 1
            out[r["holder_cik"]] = {"value": r["value"], "weight": r["value"] / total * 100 if total else 0.0,
                                    "action": r["action"] if known else None, "change_pct": r["change_pct"] if known else None}
    return out


def _officials(client, symbols: list[str]) -> list[dict]:
    from src.investors.officials import trades_of

    who = {p["slug"]: p for p in roster() if p["kind"] == "official"}
    rows = _all(client, "SELECT official, sum(value) AS mid, sum(value_low) AS low, sum(value_high) AS high FROM official_positions "
                        "WHERE symbol IN {s:Array(String)} AND kind IN ('stock', 'fund') AND value > 0 GROUP BY official ORDER BY mid DESC", s=symbols)
    out = []
    for r in rows:
        if not (p := who.get(r["official"])):
            continue
        last = max((t for t in trades_of(client, p["slug"]) if t["symbol"] in symbols and t["kind"] in ("stock", "fund")
                    and t["side"] != "exchange"), key=lambda t: t["traded"], default=None)
        out.append({"id": p["slug"], "name": p["name"], "firm": p.get("firm") or "", "low": r["low"], "high": r["high"],
                    "last": {"side": last["side"], "traded": last["traded"]} if last else None})
    return out


def _best(client, span: str, ends: tuple[date, date]) -> list[dict]:
    field, params = manager_field(LARGE)
    table, ret, dates = returns_over(span, ends)
    return _all(client, f"SELECT holder_cik, name, period_end, prior_period, value, positions, {ret} AS ret FROM {table} "
                        f"WHERE ret IS NOT NULL AND {field} ORDER BY ret DESC, holder_cik LIMIT {BEST}", **params, **dates)


def owners(client, symbol: str) -> dict:
    """The best managers over each horizon with their stake, the well-known
    investors who hold it or sold it last quarter, and officials."""
    symbol = symbol.upper()
    if not (meta := latest(client)):
        return {"symbol": symbol, "classes": [symbol], "period": None, "as_of": None, "choosy": CHOOSY, "best": None}
    period = meta["period"]
    symbols = _classes(client, symbol)
    head = {"symbol": symbol, "classes": symbols, "period": period, "as_of": meta["as_of"], "choosy": CHOOSY}
    if not (cusips := _cusips(client, symbols, period)):
        return head | {"best": None}
    people = {p["ciks"][0]: p for p in roster() if p.get("ciks")}
    cols = "holder_cik, name, period_end, prior_period, value, positions"
    spans = {h: ends for h, ends in spans_of(period, meta["as_of"]).items() if h != "ytd"}
    best = {h: _best(client, h, ends) for h, ends in spans.items()}
    # One who stopped filing holds we do not know what.
    popular = _all(client, f"SELECT {cols} FROM investor_summary WHERE holder_cik IN {{c:Array(UInt64)}} AND period_end >= {{p:Date}}",
                   c=list(people), p=period - timedelta(days=100))
    managers = {r["holder_cik"]: {"value": r["value"], "ciks": people.get(r["holder_cik"], {}).get("ciks") or [r["holder_cik"]],
                                  "ends": [d for d in (r["prior_period"], r["period_end"]) if d]}
                for r in [*popular, *(r for rows in best.values() for r in rows)]}
    stake = _stakes(client, managers, cusips)
    # Each on its own latest filing.
    large, own = client.query(
        "SELECT count(), countIf((holder_cik, period_end) IN (SELECT holder_cik, period_end FROM investor_positions WHERE period_end >= {p:Date} - 100 AND cusip IN {c:Array(String)})) "
        "FROM investor_summary WHERE period_end >= {p:Date} - 100 AND value >= {v:Float64}",
        parameters={"p": period, "c": cusips, "v": LARGE}).result_rows[0]

    def who(r: dict) -> dict:
        p = people.get(r["holder_cik"], {})
        return {"id": p.get("slug") or f"cik-{r['holder_cik']}", "name": p.get("name") or tidy(r["name"]), "firm": p.get("firm") or ""}

    officials = _officials(client, symbols)
    face = _photos(client)
    return head | {
        "large": {"managers": large, "own": own},
        "spans": {h: {"from": a, "to": b} for h, (a, b) in spans.items()},
        "best": {h: [who(r) | {"rank": i, "return": r["ret"], "stake": stake.get(r["holder_cik"])} for i, r in enumerate(rows, 1)]
                 for h, rows in best.items()},
        "popular": sorted((who(r) | {"photo": face.get(people[r["holder_cik"]]["slug"]), "positions": r["positions"], "stake": s}
                           for r in popular if (s := stake.get(r["holder_cik"]))), key=lambda x: (-x["stake"]["weight"], x["name"])),
        "officials": [o | {"photo": face.get(o["id"])} for o in officials]}

"""Top Investors: what the pages ask of the investor tables. Queries and the
shaping of their rows; the routes are `src.api.routes.investors`."""
from __future__ import annotations

import re
from datetime import date, timedelta

from src.investors.roster import roster

#: The managers a ranking of everyone draws from: big enough to matter, spread
#: enough that it is a portfolio, and filing every quarter.
MIN_POSITIONS = 10
MAX_TOP_WEIGHT = 50.0
OTHER = "Funds and other"
HORIZONS = {"ytd": "ret_ytd", "1y": "ret_1y", "3y": "ret_3y", "5y": "ret_5y"}
SHOWN = 250
_TIDY = {"LLC", "LP", "LLP", "PLC", "NV", "SA", "AG", "USA", "ETF", "II", "III", "IV", "AQR", "TCI", "PNC", "UBS", "BNP",
         "HSBC", "ADR", "REIT", "US", "AB", "QVT", "MHR", "SPDR", "S&P"}


def tidy(name: str) -> str:
    """A filer's or issuer's name as a person would write it. Pure."""
    name = re.sub(r"\s+", " ", re.sub(r"\s*/[A-Z]{2,4}/?\s*$", "", name)).strip()
    if name != name.upper():
        return name
    out: list[str] = []
    for w in name.split(" "):
        bare = re.sub(r"[^A-Z&]", "", w)
        if out and bare in ("OF", "AND", "THE", "DE", "IN", "FOR"):
            out.append(w.lower())
            continue
        out.append(w if bare in _TIDY or re.fullmatch(r"(?:[A-Z]\.)+", w) or re.search(r"\d", w)
                   or re.fullmatch(r"[XVI]{2,},?", w) else
                   w.capitalize() if "-" not in w else "-".join(p.capitalize() for p in w.split("-")))
    return " ".join(out)


def by_slug(slug: str) -> dict | None:
    return next((p for p in roster() if p["slug"] == slug), None)


def _one(client, sql: str, **p) -> dict | None:
    r = client.query(sql, parameters=p)
    return dict(zip(r.column_names, r.result_rows[0], strict=True)) if r.result_rows else None


def _all(client, sql: str, **p) -> list[dict]:
    r = client.query(sql, parameters=p)
    return [dict(zip(r.column_names, row, strict=True)) for row in r.result_rows]


_SUMMARY = ("holder_cik, name, period_end, prior_period, filed, value, value_prior, positions, top10_pct, turnover_pct, new_count, "
            "added_count, trimmed_count, sold_count, first_period, quarters, covered, ret_ytd, ret_1y, ret_3y, ret_5y, copied_1y, "
            "copied_3y, copied_5y, drawdown, top, as_of")


def _top(rows) -> list[dict]:
    return [{"symbol": s, "name": tidy(n), "weight": w} for s, n, w in rows]


def _manager(r: dict, person: dict | None = None) -> dict:
    p = person or {}
    returns = {k: r[c] for k, c in HORIZONS.items()}
    return {"id": p.get("slug") or f"cik-{r['holder_cik']}", "kind": p.get("kind", "manager"), "name": p.get("name") or tidy(r["name"]),
            "firm": p.get("firm") or "", "style": p.get("style") or "", "cik": r["holder_cik"],
            "period": r["period_end"], "filed": r["filed"], "value": r["value"], "value_prior": r["value_prior"],
            "positions": r["positions"], "top10_pct": r["top10_pct"], "turnover_pct": r["turnover_pct"],
            "moves": {"new": r["new_count"], "added": r["added_count"], "trimmed": r["trimmed_count"], "sold": r["sold_count"]},
            "returns": returns, "copied": {"1y": r["copied_1y"], "3y": r["copied_3y"], "5y": r["copied_5y"]},
            "drawdown": r["drawdown"], "top": _top(r["top"])}


def latest(client) -> dict | None:
    """The quarter most have filed for (a new one's filings arrive over six
    weeks), and the day the returns run to."""
    return _one(client, "SELECT period_end AS period, max(as_of) AS as_of FROM investor_summary GROUP BY period_end ORDER BY count() DESC LIMIT 1")


def spans_of(period: date, as_of: date) -> dict[str, tuple[date, date]]:
    """The dates each return runs between. The last quarter is the one the
    filings cover, so it is also the one their trades were made in. Pure."""
    from src.investors.returns import half_year_back, years_back

    before = date(period.year, period.month - 2, 1) - timedelta(days=1)
    return {"1q": (before, period), "6m": (half_year_back(as_of), as_of), "ytd": (date(as_of.year - 1, 12, 31), as_of),
            **{f"{n}y": (years_back(as_of, n), as_of) for n in (1, 3, 5)}}


def returns_over(span: str, ends: tuple[date, date], copied: bool = False) -> tuple[str, str, dict]:
    """The table to rank from, its return column, and the query's parameters.
    The summary has the years' returns; the others are read off the curve, for
    those it is drawn for on both days."""
    if span in HORIZONS:
        return "investor_summary", HORIZONS[span] if not copied or span == "ytd" else f"copied_{span}", {}
    line = "copied" if copied else "held"
    return (f"investor_summary INNER JOIN (SELECT holder_cik, maxIf({line}, dt = {{first:Date}}) AS a, maxIf({line}, dt = {{last:Date}}) AS b, "
            "(b / a - 1) * 100 AS over_span FROM investor_curve WHERE dt = {first:Date} OR dt = {last:Date} GROUP BY holder_cik "
            "HAVING a > 0 AND b > 0) AS c USING (holder_cik)", "over_span", {"first": ends[0], "last": ends[1]})


def benchmark(client, spans: dict[str, tuple[date, date]]) -> dict:
    """The S&P 500 (SPY, dividends in) over the same dates."""
    out = {}
    for k, (d, as_of) in spans.items():
        r = client.query("SELECT (SELECT argMax(adj_close, dt) FROM eod_bars FINAL WHERE symbol = 'SPY' AND dt <= {b:Date}) / "
                         "argMax(adj_close, dt) FROM eod_bars FINAL WHERE symbol = 'SPY' AND dt <= {a:Date} AND dt > {a:Date} - 10",
                         parameters={"a": d, "b": as_of}).result_rows
        out[k] = (r[0][0] - 1) * 100 if r and r[0][0] else None
    return out


def _years(as_of: date) -> dict[str, tuple[date, date]]:
    return {k: v for k, v in spans_of(as_of.replace(month=12), as_of).items() if k in HORIZONS}


def overview(client) -> dict:
    """The popular portfolios, with the newest quarter and the index's returns."""
    people = roster()
    ciks = [p["ciks"][0] for p in people if p.get("ciks")]
    rows = {r["holder_cik"]: r for r in _all(client, f"SELECT {_SUMMARY} FROM investor_summary WHERE holder_cik IN {{c:Array(UInt64)}}",
                                             c=ciks)}
    face = {r["slug"]: r for r in _all(client, "SELECT * FROM investor_people FINAL")}
    official = {r["official"]: r for r in _all(client, "SELECT * FROM official_summary")}
    meta = _one(client, "SELECT max(as_of) AS as_of, max(period_end) AS period, countIf(period_end = (SELECT max(period_end) FROM "
                        "investor_summary)) AS filers FROM investor_summary") or {}
    out = []
    for p in people:
        f = face.get(p["slug"], {})
        look = {"photo": {k: f[f"photo_{k}"] for k in ("url", "page", "credit", "license")} if f.get("photo_url") else None,
                "views": f.get("views_90d")}
        if p["kind"] == "official":
            if (r := official.get(p["slug"])) and r["positions"]:
                out.append(_official(p, r) | look)
        elif r := rows.get(p["ciks"][0]):
            out.append(_manager(r, p) | look | {"stale": r["period_end"] < meta["period"] - timedelta(days=100)})
    out.sort(key=lambda x: (-(x["views"] or 0), x["name"]))
    return {"as_of": meta.get("as_of"), "period": meta.get("period"), "filers": meta.get("filers"),
            "benchmark": benchmark(client, _years(meta["as_of"])), "popular": out,
            "crowd": crowd(client, meta["period"], meta["as_of"]), "official_trades": _latest_trades(client, meta["as_of"])}


#: A manager with more positions than this holds some of everything: its buying
#: says nothing about a stock.
CHOOSY = 300


def crowd(client, period: date, as_of: date, each: int = 8) -> dict:
    """What the well-known investors and funds bought, sold and held most in the
    latest quarter, counting investors and not dollars."""
    import polars as pl

    from src.investors.changes import changes

    who = {p["ciks"][0]: p for p in roster() if p["kind"] in ("investor", "fund") and p.get("ciks")}
    rows = client.query("SELECT holder_cik, prior_period FROM investor_summary WHERE holder_cik IN {c:Array(UInt64)} AND period_end = {p:Date} "
                        "AND prior_period IS NOT NULL AND positions <= {m:UInt32}",
                        parameters={"c": list(who), "p": period, "m": CHOOSY}).result_rows
    priors = {r[1] for r in rows}
    if not rows or len(priors) != 1:
        return {"investors": 0, "bought": [], "sold": [], "held": []}
    prior = priors.pop()
    pos, sec = _frames(client, [r[0] for r in rows], apart=True, periods=[prior, period])
    ch = changes(*(pos.filter(pl.col("period_end") == e) for e in (prior, period)),
                 *(sec.filter(pl.col("period_end") == e) for e in (prior, period))).filter(pl.col("symbol") != "")

    by = ch.group_by("symbol", "holder_cik").agg(pl.col("issuer").first(), pl.col("traded").sum(), pl.col("value").sum(),
                                                 pl.col("action").is_in(["new"]).any().alias("new"), pl.col("action").is_in(["sold"]).any().alias("out"),
                                                 pl.col("action").is_in(["held", "gone"]).all().alias("still"))
    did = by.with_columns(pl.when(pl.col("still") | (pl.col("traded") == 0)).then(0).otherwise(pl.col("traded").sign()).alias("side"))
    per = did.sort("value", descending=True).group_by("symbol").agg(
        pl.col("issuer").first(), pl.col("value").sum(), (pl.col("side") > 0).sum().alias("buyers"), (pl.col("side") < 0).sum().alias("sellers"),
        (pl.col("value") > 0).sum().alias("holders"), pl.col("new").sum().alias("new"), pl.col("out").sum().alias("out"),
        pl.col("holder_cik").filter(pl.col("side") > 0).alias("bought"), pl.col("holder_cik").filter(pl.col("side") < 0).alias("sold"),
        pl.col("holder_cik").filter(pl.col("value") > 0).alias("held")).with_columns(
            (pl.col("buyers").cast(pl.Int32) - pl.col("sellers").cast(pl.Int32)).alias("net"))

    def shaped(df, whose):
        market = _market(client, df["symbol"].to_list(), period, as_of)
        return [{"symbol": r["symbol"], "name": market.get(r["symbol"], {}).get("name") or tidy(r["issuer"]),
                 **{k: r[k] for k in ("buyers", "sellers", "holders", "new", "out")}, "since_pct": market.get(r["symbol"], {}).get("since"),
                 "who": [{"id": who[c]["slug"], "name": who[c]["name"]} for c in r[whose]]} for r in df.iter_rows(named=True)]

    return {"investors": len(rows),
            "bought": shaped(per.filter(pl.col("net") > 0).sort(["net", "buyers", "value"], descending=True).head(each), "bought"),
            "sold": shaped(per.filter(pl.col("net") < 0).sort(["net", "sellers", "value"], descending=[False, True, True]).head(each), "sold"),
            "held": shaped(per.sort(["holders", "value"], descending=True).head(each), "held")}


def _latest_trades(client, as_of: date, each: int = 12) -> list[dict]:
    """The newest trades officials have disclosed: a line per person, day, stock and side."""
    from src.investors.officials import trades_of

    names = {p["slug"]: p["name"] for p in roster() if p["kind"] == "official"}
    rows: list[dict] = []
    for slug in names:
        by: dict[tuple, list[dict]] = {}
        for r in trades_of(client, slug):
            if r["symbol"] and r["kind"] in ("stock", "option", "fund") and r["side"] != "exchange":
                by.setdefault((r["traded"], r["symbol"], r["side"]), []).append(r)
        lines = [{"official": slug, "symbol": s, "asset": g[0]["asset"], "side": side, "traded": day, "filed": max(r["filed"] for r in g),
                  "low": sum(r["low"] for r in g), "high": None if any(r["high"] is None for r in g) else sum(r["high"] for r in g), "n": len(g)}
                 for (day, s, side), g in by.items()]
        rows += sorted((r for r in lines if r["filed"] >= as_of - timedelta(days=120)), key=lambda r: (r["traded"], r["low"]), reverse=True)[:4]
    rows = sorted(rows, key=lambda r: (r["traded"], r["low"]), reverse=True)[:each]
    market = _market(client, sorted({r["symbol"] for r in rows}), as_of, as_of, check=False)
    return [{"id": r["official"], "who": names[r["official"]], "symbol": r["symbol"],
             "name": market.get(r["symbol"], {}).get("name") or tidy(r["asset"]), "side": r["side"], "traded": r["traded"], "filed": r["filed"],
             "low": r["low"], "high": r["high"], "trades": r["n"]} for r in rows]


def _official(p: dict, r: dict) -> dict:
    return {"id": p["slug"], "kind": "official", "name": p["name"], "firm": p["firm"], "style": p["style"], "period": r["start_as_of"],
            "filed": r["last_filed"], "value": r["value"], "value_low": r["value_low"], "value_high": r["value_high"],
            "positions": r["positions"], "last_trade": r["last_trade"], "buys": r["buys_12m"], "sells": r["sells_12m"],
            "since": {"count": r["buys_priced"], "return": r["buys_return"], "market": r["buys_market"], "excess": r["buys_excess"], "beat_pct": r["buys_beat_pct"]},
            "unread": {"rows": r["rows_unread"], "documents": r["unreadable"]}, "top": _top(r["top"])}


def manager_field(min_value: float) -> tuple[str, dict]:
    """The managers a ranking is made among: reporting now, large enough, and
    neither a handful of stocks nor one."""
    return (f"period_end >= (SELECT max(period_end) FROM investor_summary) - 100 AND value >= {{v:Float64}} "
            f"AND min_positions >= {MIN_POSITIONS} AND tupleElement(top[1], 3) <= {MAX_TOP_WEIGHT}", {"v": min_value})


def ranking(client, horizon: str, universe: str, copied: bool, min_value: float, limit: int) -> dict:
    """The best returns over a horizon. `copied` ranks by what following the
    filings would have returned, bought the day each was due."""
    now = latest(client)
    ends = spans_of(now["period"], now["as_of"])[horizon] if now else (date.min, date.min)
    table, col, dates = returns_over(horizon, ends, copied)
    known = {p["ciks"][0]: p for p in roster() if p.get("ciks")}
    field, params = ("period_end >= (SELECT max(period_end) FROM investor_summary) - 100 AND holder_cik IN {c:Array(UInt64)}",
                     {"c": list(known)}) if universe == "known" else manager_field(min_value)
    params |= dates
    cond = f"{col} IS NOT NULL AND {field}"
    n, median = client.query(f"SELECT count(), quantile(0.5)({col}) FROM {table} WHERE {cond}", parameters=params).result_rows[0]
    rows = _all(client, f"SELECT {_SUMMARY}, {col} AS ret FROM {table} WHERE {cond} ORDER BY ret DESC, holder_cik LIMIT {{n:UInt32}}", **params, n=limit)
    beat = None
    bench = benchmark(client, {horizon: ends}) if rows else {}
    if rows and bench.get(horizon) is not None:
        beat = client.query(f"SELECT countIf({col} > {{b:Float64}}) / count() * 100 FROM {table} WHERE {cond}",
                            parameters=params | {"b": bench[horizon]}).result_rows[0][0]
    face = {r["slug"]: r for r in _all(client, "SELECT * FROM investor_people FINAL")}
    out = []
    for r in rows:
        p = known.get(r["holder_cik"])
        f = face.get(p["slug"], {}) if p else {}
        out.append(_manager(r, p) | {"return": r["ret"], "photo": {k: f[f"photo_{k}"] for k in ("url", "page", "credit", "license")} if f.get("photo_url") else None})
    return {"horizon": horizon, "universe": universe, "copied": copied, "ranked": n, "median": median if n else None, "beat_pct": beat,
            "benchmark": bench.get(horizon), "as_of": rows[0]["as_of"] if rows else None,
            "from": ends[0] if rows else None, "to": ends[1] if rows else None, "rows": out}


# --- one manager ----------------------------------------------------------------

def _frames(client, ciks: list[int], apart: bool = False, periods: list[date] | None = None):
    """The positions and securities of one manager's numbers, or of several
    managers kept `apart`."""
    import polars as pl

    from src.investors.returns import larger_report

    params: dict[str, list] = {"c": ciks}
    when = ""
    if periods:
        params["p"], when = periods, " AND period_end IN {p:Array(Date)}"
    pos = pl.from_arrow(client.query_arrow(
        "SELECT holder_cik, period_end, cusip, symbol, issuer, shares, value, filed FROM investor_positions "
        "WHERE holder_cik IN {c:Array(UInt64)}" + when, parameters=params, use_strings=True))
    sec = pl.from_arrow(client.query_arrow(
        "SELECT period_end, cusip, px, split, move, basis FROM investor_securities WHERE cusip IN "
        "(SELECT DISTINCT cusip FROM investor_positions WHERE holder_cik IN {c:Array(UInt64)})" + when, parameters=params, use_strings=True))

    def days(df):
        return df.with_columns(pl.col("period_end").cast(pl.Int32).cast(pl.Date) if df["period_end"].dtype != pl.Date else pl.col("period_end"),
                               *[pl.col(c).cast(pl.Utf8) for c in ("cusip", "symbol", "issuer", "basis") if c in df.columns])

    pos, sec = days(pos), days(sec)
    # One ticker a security, its latest: a change of ticker is not a trade.
    names = pos.filter(pl.col("symbol") != "").sort("period_end").group_by("cusip").agg(pl.col("symbol").last())
    pos = pos.drop("symbol").join(names, on="cusip", how="left").with_columns(pl.col("symbol").fill_null(""))
    if apart:
        return pos.with_columns(pl.col("holder_cik").cast(pl.Int64)), sec
    pos = pos.with_columns(pl.col("holder_cik").cast(pl.Int64).alias("filer"), pl.lit(1).alias("holder_cik"))
    return larger_report(pos).drop("filer"), sec


def _units(pos, sec, ends: list[date]):
    """Shares in today's terms: each row's `units`, after every split since and
    across a change of CUSIP."""
    import polars as pl

    last = ends[-1]
    s = sec.sort("cusip", "period_end").with_columns(
        pl.col("split").reverse().cum_prod().reverse().over("cusip").alias("fwd"),
        pl.col("period_end").max().over("cusip").alias("_last"))
    # `split` on the last row leads nowhere: it is 1.
    s = s.with_columns(pl.when(pl.col("period_end") == pl.col("_last")).then(1.0).otherwise(pl.col("fwd")).alias("fwd"))
    out = pos.join(s.select("period_end", "cusip", "px", "fwd"), on=["period_end", "cusip"], how="left").with_columns(
        pl.when(pl.col("symbol") != "").then(pl.col("symbol")).otherwise(pl.col("cusip")).alias("key"),
        pl.col("fwd").fill_null(1.0), pl.col("px").fill_null(pl.col("value") / pl.col("shares")))
    # Two CUSIPs of one stock can stand on either side of a split.
    now = s.filter(pl.col("period_end") == last).select("cusip", pl.col("px").alias("px_now"))
    main = out.filter(pl.col("period_end") == last).join(now, on="cusip", how="left").group_by("key").agg(
        pl.col("px_now").sort_by("value").last().alias("px_main"))
    out = out.join(now, on="cusip", how="left").join(main, on="key", how="left")
    return out.with_columns((pl.col("shares") * pl.col("fwd") * (pl.col("px_now") / pl.col("px_main")).fill_null(1.0)).alias("units"))


def _cost(series: list[tuple[date, float, float]], first: date) -> tuple[float | None, date, bool]:
    """(estimated price paid, first held, whether it began before our data) of a
    position from its (quarter, units, price) history, oldest first and without
    gaps. What was added in a quarter is priced midway between its two ends."""
    units = paid = 0.0
    began, open_start = series[0][0], series[0][0] == first
    prev_px = None
    for _, u, px in series:
        at = (px + prev_px) / 2 if prev_px else px
        if u > units:
            paid += (u - units) * at
        elif units:
            paid *= u / units
        units, prev_px = u, px
    return (None if open_start or not units else paid / units), began, open_start


def detail(client, ident: str) -> dict | None:
    import polars as pl

    person = by_slug(ident)
    if person and person["kind"] == "official":
        return official_detail(client, person)
    if person:
        ciks = person["ciks"]
    elif re.fullmatch(r"cik-\d{1,10}", ident):
        ciks = [int(ident[4:])]
        # A manager on the roster has one address, its name.
        person = next((p for p in roster() if ciks[0] in p.get("ciks", [])), None)
        ciks = person["ciks"] if person else ciks
    else:
        return None
    row = _one(client, f"SELECT {_SUMMARY} FROM investor_summary WHERE holder_cik = {{c:UInt64}}", c=ciks[0])
    if not row:
        return None
    pos, sec = _frames(client, ciks)
    ends = sorted(e for e in pos["period_end"].unique().to_list() if e <= row["period_end"])
    pos = pos.filter(pl.col("period_end") <= row["period_end"])
    u = _units(pos, sec, ends)
    by = u.group_by("key", "period_end").agg(
        pl.col("symbol").first(), pl.col("issuer").first(), pl.col("units").sum(), pl.col("value").sum(),
        (pl.col("shares").sum()).alias("shares"))
    by = by.with_columns((pl.col("value") / pl.col("value").sum().over("period_end") * 100).alias("weight"),
                         (pl.col("value") / pl.col("units")).alias("px"))
    now = by.filter(pl.col("period_end") == ends[-1]).sort("value", descending=True)
    shown = now.head(SHOWN)
    hist: dict[str, dict[date, tuple[float, float, float]]] = {}
    for k, e, un, w, px in by.filter(pl.col("key").is_in(shown["key"].to_list())).select("key", "period_end", "units", "weight", "px").iter_rows():
        hist.setdefault(k, {})[e] = (un, w, px)
    ch = _quarter(pos, sec, ends[-1])
    action = {r["key"]: r for r in ch} if ch is not None else {}
    market = _market(client, [s for s in now["symbol"].to_list() if s], row["period_end"], row["as_of"])
    recent = ends[-8:]
    holdings = []
    for r in shown.iter_rows(named=True):
        h = hist[r["key"]]
        run: list[tuple[date, float, float]] = []
        for e in reversed(ends):
            if e not in h or (run and _gap(e, run[-1][0])):
                break
            run.append((e, h[e][0], h[e][2]))
        cost, began, before = _cost(run[::-1], ends[0])
        m = market.get(r["symbol"], {})
        a = action.get(r["key"], {})
        price = m.get("price")
        holdings.append({
            "symbol": r["symbol"], "name": m.get("name") or tidy(r["issuer"]), "sector": m.get("sector") or "", "shares": r["shares"],
            "value": r["value"], "weight": r["weight"], "reported_price": r["value"] / r["shares"],
            "action": a.get("action"), "change_pct": a.get("change_pct"), "since_first": began, "since_before_data": before,
            "est_cost": cost if price else None, "price": price, "since_pct": m.get("since"),
            "est_gain_pct": (price / cost - 1) * 100 if price and cost else None,
            "trend": [h[e][0] if e in h else 0.0 for e in recent]})
    sectors: dict[str, float] = {}
    for s, w in now.select("symbol", "weight").iter_rows():
        k = market.get(s, {}).get("sector") or OTHER
        sectors[k] = sectors.get(k, 0) + w
    out = _manager(row, person) | {
        "photo": _photo(client, person), "as_of": row["as_of"], "first_period": row["first_period"], "covered": row["covered"],
        "benchmark": benchmark(client, _years(row["as_of"])), "quarters": recent, "holdings": holdings,
        "sectors": [{"sector": k, "weight": v} for k, v in sorted(sectors.items(), key=lambda x: -x[1])],
        "curve": _curve(client, ciks[0], row["as_of"]), "timeline": _timeline(pos, sec, ends),
        "options": _options(client, ciks[0], row["period_end"]),
        "last_moves": moves_of(ch, market, client, row) if ch is not None else None,
        "filings_url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={ciks[0]:010d}&type=13F-HR&dateb=&owner=include&count=40"}
    return out


def _gap(a: date, b: date) -> bool:
    return (b - a).days > 100


def _photos(client) -> dict[str, dict]:
    return {r["slug"]: {k: r[f"photo_{k}"] for k in ("url", "page", "credit", "license")}
            for r in _all(client, "SELECT * FROM investor_people FINAL WHERE photo_url != ''")}


def _photo(client, person: dict | None) -> dict | None:
    f = _one(client, "SELECT * FROM investor_people FINAL WHERE slug = {s:String}", s=person["slug"]) if person else None
    return {k: f[f"photo_{k}"] for k in ("url", "page", "credit", "license")} if f and f["photo_url"] else None


def _market(client, symbols: list[str], period: date, as_of: date, check: bool = True) -> dict[str, dict]:
    """Name, sector, latest price, and the price's change since the filing's date.
    With `check`, no price where the quote on that date is not the one the
    filings imply: another company's ticker, or a split since the last filing."""
    if not symbols:
        return {}
    out = {s: {"name": tidy(n), "sector": "" if sec == "Unknown" else sec} for s, n, sec in client.query(
        "SELECT symbol, name, sector FROM company_profiles FINAL WHERE symbol IN {s:Array(String)}", parameters={"s": symbols}).result_rows}
    filed = dict(client.query(
        "SELECT p.symbol, p.px / f.ratio FROM (SELECT symbol, cusip, px FROM investor_securities WHERE period_end = {p:Date} "
        "AND symbol IN {s:Array(String)} ORDER BY filers DESC LIMIT 1 BY symbol) AS p "
        "INNER JOIN (SELECT cusip, arrayProduct(groupArray(split)) AS ratio FROM investor_securities WHERE period_end >= {p:Date} GROUP BY cusip) AS f "
        "ON p.cusip = f.cusip", parameters={"s": symbols, "p": period}).result_rows) if check else {}
    for s, a, b in client.query(
            "SELECT symbol, argMaxIf(close, dt, dt <= {p:Date}), argMax(close, dt) FROM eod_bars FINAL WHERE symbol IN {s:Array(String)} "
            "AND dt > {p:Date} - 8 AND dt <= {d:Date} AND close > 0 GROUP BY symbol HAVING max(dt) >= {d:Date} - 8",
            parameters={"s": symbols, "p": period, "d": as_of}).result_rows:
        if check and not (a and s in filed and abs(filed[s] / a - 1) <= 0.1):
            continue
        out.setdefault(s, {}).update(price=b, since=(b / a - 1) * 100 if a else None)
    return out


def _curve(client, cik: int, as_of: date) -> list[dict]:
    """The portfolio at each month's end, with the S&P 500 from the same start."""
    rows = client.query("SELECT dt, held, copied FROM investor_curve WHERE holder_cik = {c:UInt64} ORDER BY dt",
                        parameters={"c": cik}).result_rows
    if not rows:
        return []
    spy = client.query("SELECT dt, adj_close FROM eod_bars FINAL WHERE symbol = 'SPY' AND dt >= {a:Date} - 10 AND dt <= {b:Date} ORDER BY dt",
                       parameters={"a": rows[0][0], "b": as_of}).result_rows
    out, i, base = [], 0, None
    for d, held, copied in rows:
        while i + 1 < len(spy) and spy[i + 1][0] <= d:
            i += 1
        base = base or spy[i][1]
        out.append({"date": d, "held": held, "copied": copied, "spy": spy[i][1] / base * 100})
    return out


def _quarter(pos, sec, end: date):
    """The changes that led to a quarter's filing, or None without the one before."""
    import polars as pl

    from src.investors.changes import changes

    ends = sorted(pos["period_end"].unique().to_list())
    i = ends.index(end)
    if not i or _gap(ends[i - 1], end):
        return None
    p, c = (pos.filter(pl.col("period_end") == e) for e in (ends[i - 1], end))
    return changes(p, c, sec.filter(pl.col("period_end") == ends[i - 1]), sec.filter(pl.col("period_end") == end)).to_dicts()


def _timeline(pos, sec, ends: list[date]) -> list[dict]:
    import polars as pl

    from src.investors.changes import changes, summarise

    out = []
    for i, e in enumerate(ends):
        c = pos.filter(pl.col("period_end") == e)
        r = {"period": e, "filed": c["filed"].max(), "value": c["value"].sum(), "positions": c["cusip"].n_unique(),
             "new": None, "added": None, "trimmed": None, "sold": None, "turnover_pct": None}
        if i and not _gap(ends[i - 1], e):
            s = summarise(changes(pos.filter(pl.col("period_end") == ends[i - 1]), c, sec.filter(pl.col("period_end") == ends[i - 1]),
                                  sec.filter(pl.col("period_end") == e))).to_dicts()[0]
            r |= {"new": s["new_count"], "added": s["added_count"], "trimmed": s["trimmed_count"], "sold": s["sold_count"],
                  "turnover_pct": s["turnover_pct"]}
        out.append(r)
    return out


def moves_of(ch: list[dict], market: dict, client, row: dict, each: int = 40) -> dict:
    """What was bought and sold in a quarter, largest first."""
    total = sum(r["value"] for r in ch) or 1.0
    before = sum(r["value_before"] for r in ch) or 1.0
    missing = [r["symbol"] for r in ch if r["symbol"] and r["symbol"] not in market]
    market = market | _market(client, missing, row["period_end"], row["as_of"])

    def shape(r):
        m = market.get(r["symbol"], {})
        return {"symbol": r["symbol"], "name": m.get("name") or tidy(r["issuer"]), "sector": m.get("sector") or "", "action": r["action"],
                "shares": r["shares"], "shares_before": r["shares_before"], "value": r["value"], "value_before": r["value_before"],
                "weight": r["value"] / total * 100, "weight_before": r["value_before"] / before * 100,
                "change_pct": r["change_pct"], "traded": r["traded"], "since_pct": m.get("since")}

    bought = sorted((r for r in ch if r["action"] in ("new", "added")), key=lambda r: -r["traded"])
    sold = sorted((r for r in ch if r["action"] in ("sold", "trimmed")), key=lambda r: r["traded"])
    gone = [r for r in ch if r["action"] == "gone"]
    count = {a: sum(r["action"] == a for r in ch) for a in ("new", "added", "trimmed", "sold", "held", "gone")}
    return {"period": row["period_end"], "counts": count, "bought": [shape(r) for r in bought[:each]], "sold": [shape(r) for r in sold[:each]],
            "gone": [shape(r) for r in sorted(gone, key=lambda r: -r["value_before"])[:10]],
            "bought_value": sum(r["traded"] for r in bought), "sold_value": -sum(r["traded"] for r in sold)}


def quarter(client, ident: str, period: date) -> dict | None:
    """The purchases and sales behind any quarter's filing."""
    person = by_slug(ident)
    ciks = person.get("ciks") if person else [int(ident[4:])] if re.fullmatch(r"cik-\d{1,10}", ident) else None
    if not ciks:
        return None
    row = _one(client, f"SELECT {_SUMMARY} FROM investor_summary WHERE holder_cik = {{c:UInt64}}", c=ciks[0])
    pos, sec = _frames(client, ciks)
    if not row or period not in pos["period_end"].unique().to_list():
        return None
    ch = _quarter(pos, sec, period)
    return moves_of(ch, {}, client, row | {"period_end": period}) if ch is not None else None


def _options(client, cik: int, period: date) -> dict | None:
    """Puts and calls the filing lists. They are worth what the shares under
    them are, not what was paid, and are in none of the figures."""
    r = client.query("SELECT put_call, sum(value) FROM institutional_option_positions FINAL WHERE holder_cik = {c:UInt64} AND "
                     "period_end = {p:Date} GROUP BY put_call", parameters={"c": cik, "p": period}).result_rows
    v = {str(k).lower(): float(x) for k, x in r}
    return {"calls": v.get("call", 0.0), "puts": v.get("put", 0.0)} if any(v.values()) else None


# --- an official ----------------------------------------------------------------

def official_detail(client, person: dict) -> dict | None:
    from src.investors.officials import trades_of

    slug = person["slug"]
    s = _one(client, "SELECT * FROM official_summary WHERE official = {o:String}", o=slug)
    if not s:
        return None
    pos = _all(client, "SELECT symbol, asset, kind, shares, value, value_low, value_high, last_trade FROM official_positions "
                       "WHERE official = {o:String} ORDER BY value DESC", o=slug)
    trades = sorted(trades_of(client, slug), key=lambda t: (t["traded"], t["low"]), reverse=True)
    docs = _all(client, "SELECT doc_id, kind, filed, as_of, url, rows_read, rows_unread, readable FROM official_filings FINAL "
                        "WHERE official = {o:String} ORDER BY filed DESC", o=slug)
    symbols = sorted({r["symbol"] for r in [*pos, *trades] if r["symbol"]})
    as_of = s["as_of"]
    market = _market(client, symbols, as_of, as_of, check=False)
    recent = trades[:500]
    since = _trade_returns(client, recent, as_of)
    url = {d["doc_id"]: d["url"] for d in docs}
    total = s["value"] or 1.0
    months: dict[str, dict] = {}
    for t in trades:
        if t["kind"] in ("stock", "fund", "option"):
            m = months.setdefault(t["traded"].strftime("%Y-%m"), {"buy": 0.0, "sell": 0.0, "buys": 0, "sells": 0})
            mid = (t["low"] + (t["high"] or t["low"])) / 2
            side = "buy" if t["side"] == "buy" else "sell" if t["side"].startswith("sell") else None
            if side:
                m[side] += mid
                m[side + "s"] += 1
    sectors: dict[str, float] = {}
    for r in pos:
        k = market.get(r["symbol"], {}).get("sector") or OTHER
        sectors[k] = sectors.get(k, 0) + r["value"] / total * 100
    return _official(person, s) | {
        "as_of": as_of, "photo": _photo(client, person),
        "holdings": [{"symbol": r["symbol"], "name": market.get(r["symbol"], {}).get("name") or tidy(r["asset"]),
                      "sector": market.get(r["symbol"], {}).get("sector") or "", "value": r["value"], "value_low": r["value_low"],
                      "value_high": r["value_high"], "weight": r["value"] / total * 100, "last_trade": r["last_trade"]}
                     for r in pos[:SHOWN]],
        "sectors": [{"sector": k, "weight": v} for k, v in sorted(sectors.items(), key=lambda x: -x[1])],
        "trades": [{"symbol": t["symbol"], "name": market.get(t["symbol"], {}).get("name") or tidy(t["asset"]), "kind": t["kind"],
                    "side": t["side"], "traded": t["traded"], "filed": t["filed"], "low": t["low"], "high": t["high"],
                    "since_pct": since.get((t["symbol"], t["traded"])) if t["kind"] in ("stock", "fund") else None, "url": url.get(t["doc_id"], "")} for t in recent],
        "trades_total": len(trades), "trades_from": min((t["traded"] for t in trades), default=None),
        "months": [{"month": k} | v for k, v in sorted(months.items())][-36:],
        "documents": [{k: d[k] for k in ("kind", "filed", "as_of", "url", "rows_read", "rows_unread", "readable")} for d in docs]}


def _trade_returns(client, trades: list[dict], as_of: date) -> dict[tuple[str, date], float]:
    """The price's change since each trade's day."""
    want = sorted({(t["symbol"], t["traded"]) for t in trades if t["symbol"] and t["kind"] in ("stock", "fund")})
    if not want:
        return {}
    from src.investors.officials import _prices

    price = _prices(client, sorted({s for s, _ in want}))
    out = {}
    for s, d in want:
        a, b = price(s, d), price(s, as_of)
        if a and b:
            out[(s, d)] = (b / a - 1) * 100
    return out

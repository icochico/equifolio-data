"""Market-wide feeds for the dashboard's Discovery page.

Every other query in `queries.py` answers a question about one company. These
answer "what is happening across the market": who is buying their own stock,
which stocks institutions are crowding into, which activists took stakes, what
companies disclosed. All of it comes from SEC filings, so all of it may be
resold.

Three rules hold for every feed, and each exists because the raw tables broke
the answer without it:

- **One row per company.** A registrant can carry a dozen tickers: JPMorgan's
  CIK holds JPM, seven preferreds and two ETNs; Bank of America's holds 17.
  Joined naively, one Form 4 or 8-K appears once per ticker, and a preferred
  with a mis-scaled market cap tops a size-sorted list. Each company is shown
  under its primary listing: the ticker the most 13F managers hold, which is
  always the common stock (ties go to a ticker without a class suffix, then the
  shorter one).
- **Placeholders drop out.** Form 4 rows carry symbols like "NONE", "N/A" or
  "LEN, LEN.B" when the filer typed something odd. They match no company
  profile, so the join to a CIK removes them.
- **Implausible values are flagged, not ranked.** A purchase worth more than 5%
  of the company is almost always a filing error or a corporate transaction;
  ranking it silently put a $31-trillion "purchase" at the top of the list.
"""
from __future__ import annotations

from src.api import queries

import re

# The newest two 13F quarters that are complete enough to compare. A quarter's
# filings arrive over 45+ days, so the newest quarter present is a thin slice
# of early filers; one holding at least half the filers of the busiest recent
# quarter is settled (see `queries.holders` for the long version).
_SETTLED = (
    "q AS (SELECT period_end, uniqExact(holder_cik) AS filers "
    "      FROM institutional_holdings WHERE period_end >= today() - 800 "
    "      GROUP BY period_end), "
    "settled AS (SELECT period_end FROM q "
    "      WHERE filers >= (SELECT max(filers) FROM q) / 2 "
    "      ORDER BY period_end DESC LIMIT 2)"
)

# One primary ticker per CIK (module docstring).
_LISTING = (
    "held AS (SELECT symbol, uniqExact(holder_cik) AS n FROM institutional_holdings "
    "      WHERE period_end = (SELECT max(period_end) FROM settled) GROUP BY symbol), "
    "profiles AS (SELECT cik, symbol, any(name) AS name, any(sector) AS sector "
    "      FROM company_profiles FINAL WHERE symbol != '' GROUP BY cik, symbol), "
    "listing AS (SELECT p.cik AS cik, "
    "      argMax(p.symbol, (h.n, position(p.symbol, '-') = 0, -length(p.symbol))) AS symbol, "
    "      argMax(p.name, h.n) AS name, argMax(p.sector, h.n) AS sector "
    "      FROM profiles AS p LEFT JOIN held AS h ON h.symbol = p.symbol GROUP BY p.cik)"
)

# Market cap from filings (shares outstanding × the SEC-derived price), under
# the primary ticker.
_MCAP = ("mcap AS (SELECT symbol, argMax(value, dt) AS mc FROM metric_values "
         "      WHERE metric = 'market_cap' GROUP BY symbol)")

_WITH = f"WITH {_SETTLED}, {_LISTING}, {_MCAP} "

# A role of exactly "10% Owner": a large holder, not an officer or director.
_HOLDER_ONLY = "match(lower(i.insider_role), '^\\\\s*10% ?owner\\\\s*$')"

INSIDER_WHO = {
    "officers": f"AND i.insider_role != '' AND NOT {_HOLDER_ONLY}",
    "holders": f"AND {_HOLDER_ONLY}",
    "all": "",
}

#: A buy larger than this share of the company is flagged for review.
IMPLAUSIBLE_SHARE = 0.05


def insider_buys(days: int, who: str, min_cap: float, min_buyers: int,
                 min_value: float, sort: str, limit: int) -> tuple[str, dict]:
    """Open-market purchases (Form 4 code P), one row per company.

    A Form 4 is stored once per ticker it was filed under, so rows are mapped
    to their CIK and made distinct before summing; otherwise a company with two
    share classes reports every purchase twice.

    `min_value` keeps employee stock-purchase plans out of a "cluster" list:
    thirty TSMC insiders buying $122K between them is a payroll plan, not
    thirty decisions.
    """
    order = "buyers DESC, value DESC" if sort == "buyers" else "value DESC"
    sql = _WITH + (
        "SELECT l.symbol, l.name, l.sector, uniqExact(d.insider_name) AS buyers, "
        "       sum(d.value) AS value, sum(d.shares) AS shares, "
        "       argMax(d.insider_role, d.value) AS top_role, max(d.txn_date) AS last_buy, "
        "       count() AS trades, any(m.mc) AS mc "
        "FROM (SELECT DISTINCT p.cik AS cik, i.insider_name AS insider_name, "
        "             i.insider_role AS insider_role, i.txn_date AS txn_date, "
        "             i.value AS value, i.shares AS shares "
        "      FROM insider_transactions AS i FINAL "
        "      INNER JOIN profiles AS p ON p.symbol = i.symbol "
        "      WHERE i.code = 'P' AND i.filed >= today() - {days:UInt16} "
        f"        AND i.value > 0 AND i.price > 0 {INSIDER_WHO[who]}) AS d "
        "INNER JOIN listing AS l ON l.cik = d.cik "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        "GROUP BY l.symbol, l.name, l.sector "
        "HAVING buyers >= {min_buyers:UInt16} AND mc >= {min_cap:Float64} "
        "   AND value >= {min_value:Float64} "
        f"ORDER BY {order} LIMIT {{lim:UInt32}}"
    )
    return sql, {"days": days, "min_buyers": min_buyers, "min_cap": min_cap,
                 "min_value": min_value, "lim": limit}


def quarters() -> tuple[str, dict]:
    """The newest 13F quarters with their filer counts, settled or not."""
    return ("SELECT period_end, uniqExact(holder_cik) FROM institutional_holdings "
            "WHERE period_end >= today() - 400 GROUP BY period_end "
            "ORDER BY period_end DESC LIMIT 4"), {}


def holder_flows(direction: str, min_cap: float, min_holders: int,
                 limit: int, symbols: list[str] | None = None) -> tuple[str, dict]:
    """Change in the number of 13F managers holding each stock, between the
    two newest settled quarters.

    Two kinds of row are excluded because their change measures the data, not
    the managers. A new listing or spin-off (fewer than `min_holders` managers
    the quarter before) shows every holder as new. A collapse or a doubling
    within one quarter (outside 0.6–1.75× the prior count) is a CUSIP remapping
    or a share-class change; Equity Residential went from 699 holders to 31
    that way.

    With `symbols` (a portfolio's stocks), only those rows come back and none of
    those filters apply: they keep a ranking honest, but the caller asked for
    these stocks by name.
    """
    order = "DESC" if direction == "up" else "ASC"
    if symbols:
        where = "WHERE l.symbol IN {symbols:Array(String)} "
        params: dict = {"symbols": symbols, "lim": limit}
    else:
        where = ("WHERE prev.n >= {min_holders:UInt32} "
                 "  AND cur.n >= 0.6 * prev.n AND cur.n <= 1.75 * prev.n "
                 "  AND m.mc >= {min_cap:Float64} ")
        params = {"min_cap": min_cap, "min_holders": min_holders, "lim": limit}
    sql = _WITH + (
        ", h AS (SELECT symbol, period_end, uniqExact(holder_cik) AS n "
        "      FROM institutional_holdings "
        "      WHERE period_end IN (SELECT period_end FROM settled) AND symbol != '' "
        "      GROUP BY symbol, period_end), "
        "cur AS (SELECT symbol, n FROM h "
        "      WHERE period_end = (SELECT max(period_end) FROM settled)), "
        "prev AS (SELECT symbol, n FROM h "
        "      WHERE period_end = (SELECT min(period_end) FROM settled)) "
        "SELECT l.symbol, l.name, l.sector, prev.n, cur.n, "
        "       toInt64(cur.n) - toInt64(prev.n) AS d, m.mc, "
        "       (SELECT min(period_end) FROM settled), (SELECT max(period_end) FROM settled) "
        "FROM listing AS l "
        "INNER JOIN cur ON cur.symbol = l.symbol "
        "INNER JOIN prev ON prev.symbol = l.symbol "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        + where +
        f"ORDER BY d {order} LIMIT {{lim:UInt32}}"
    )
    return sql, params


def activist_stakes(days: int, kind: str, min_cap: float, limit: int) -> tuple[str, dict]:
    """Schedule 13D/13G filings, newest first, one row per filer and company.

    A filer often submits the same schedule twice in a day (an amendment or a
    joint filing); the latest filing wins. Percentages outside (0, 100] are
    parse errors and dropped.
    """
    kinds = {"13D": "AND a.filing_type LIKE '13D%'", "13G": "AND a.filing_type LIKE '13G%'",
             "all": ""}[kind]
    sql = _WITH + (
        "SELECT l.symbol, l.name, l.sector, a.filer_name, "
        "       argMax(a.filing_type, a.filed), argMax(a.pct_of_class, a.filed) AS pct, "
        "       argMax(a.shares, a.filed), max(a.filed) AS filed, "
        "       argMax(a.event_date, a.filed), any(m.mc) AS mc "
        "FROM activist_positions AS a FINAL "
        "INNER JOIN profiles AS p ON p.symbol = a.symbol "
        "INNER JOIN listing AS l ON l.cik = p.cik "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        "WHERE a.filed >= today() - {days:UInt16} "
        f"  AND a.pct_of_class > 0 AND a.pct_of_class <= 100 {kinds} "
        "GROUP BY l.symbol, l.name, l.sector, a.filer_name "
        "HAVING mc >= {min_cap:Float64} "
        "ORDER BY filed DESC, pct DESC LIMIT {lim:UInt32}"
    )
    return sql, {"days": days, "min_cap": min_cap, "lim": limit}


def events(days: int, min_cap: float, limit: int) -> tuple[str, dict]:
    """8-K filings, newest first, one row per filing. Classified in Python
    (`classify_items`) because the item text is free-form."""
    sql = _WITH + (
        "SELECT l.symbol, l.name, l.sector, any(e.filed), max(e.accepted_at) AS accepted, "
        "       any(e.items), any(e.url), e.accession, any(m.mc) AS mc "
        "FROM eightk_events AS e FINAL "
        "INNER JOIN profiles AS p ON p.symbol = e.symbol "
        "INNER JOIN listing AS l ON l.cik = p.cik "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        "WHERE e.filed >= today() - {days:UInt16} "
        "GROUP BY l.symbol, l.name, l.sector, e.accession "
        "HAVING mc >= {min_cap:Float64} "
        "ORDER BY accepted DESC LIMIT {lim:UInt32}"
    )
    return sql, {"days": days, "min_cap": min_cap, "lim": limit}


def deals(days: int, min_cap: float, limit: int) -> tuple[str, dict]:
    """M&A and asset deals disclosed on 8-K (items 1.01, 2.01, 3.02), newest first."""
    sql = _WITH + (
        "SELECT l.symbol, l.name, d.filed, d.item, d.status, d.role, d.counterparty, "
        "       d.cash, d.consideration, d.per_share, d.url, d.accession, m.mc "
        "FROM corporate_deals AS d FINAL "
        "INNER JOIN listing AS l ON l.cik = d.cik "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        "WHERE d.filed >= today() - {days:UInt16} AND m.mc >= {min_cap:Float64} "
        "ORDER BY d.filed DESC, d.cash DESC NULLS LAST LIMIT {lim:UInt32}"
    )
    return sql, {"days": days, "min_cap": min_cap, "lim": limit}


#: Securities whose sale dilutes existing holders, now or on conversion or
#: exercise (transform/eightk_classify.DILUTIVE, repeated here so the serving
#: layer does not import the classifier).
DILUTIVE = ("common_stock", "at_the_market", "convertible", "warrants")


def dilution(days: int, min_cap: float, kinds: list[str], min_confidence: float,
             limit: int) -> tuple[str, dict]:
    """8-Ks that sell, or set up the sale of, new dilutive securities, newest
    first, as Jev classified them (eightk_classifications).

    Two of its answers must agree: the kind of security is dilutive, and the
    filing does sell or set up a sale (issues_securities). A SPAC's filings
    are left out: its trust deposits and IPO units dilute no shareholder base.
    """
    sql = _WITH + (
        "SELECT l.symbol, l.name, l.sector, c.filed, c.securities_kind, "
        "       c.securities_confidence, c.headline, c.price_relevance, c.cik, c.accession, "
        "       m.mc "
        "FROM eightk_classifications AS c FINAL "
        "INNER JOIN listing AS l ON l.cik = c.cik "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        "WHERE c.filed >= today() - {days:UInt16} "
        "  AND c.securities_kind IN {kinds:Array(String)} "
        "  AND c.securities_confidence >= {conf:Float32} AND c.issues_securities >= 0.5 "
        "  AND c.event_type != 'spac' AND m.mc >= {min_cap:Float64} "
        "ORDER BY c.filed DESC, c.price_relevance DESC LIMIT {lim:UInt32}"
    )
    return sql, {"days": days, "kinds": kinds, "conf": min_confidence, "min_cap": min_cap,
                 "lim": limit}


#: A company whose market cap has not been recomputed for this long has
#: stopped filing (delisted, acquired); its last metrics are history, not a
#: screen result.
STALE_DAYS = 120


def screen(filters: list[tuple[str, str, float]], columns: list[str], order_by: str,
           desc: bool, min_cap: float, sector: str | None, limit: int,
           offset: int) -> tuple[str, dict, list[str]]:
    """Companies whose latest metric values pass every filter, one row per
    company under its primary listing.

    `queries.screen` answers per ticker: a bank's preferreds pass a screen
    beside its common stock, and a company that stopped filing in 2019 still
    passes on its last numbers. This version restricts to primary listings
    whose market cap is current. Metric ids are bound as parameters and
    pivoted to positional columns, so no caller string becomes SQL; the
    comparison operators come from `queries.SCREEN_OPS`.

    Returns (sql, params, metric order); rows are (symbol, name, sector,
    total, <one value per metric in that order>).
    """
    from src.api.queries import SCREEN_OPS

    metrics = list(dict.fromkeys([m for m, _, _ in filters] + [order_by] + columns
                                 + ["market_cap"]))
    col = {m: f"c{i}" for i, m in enumerate(metrics)}
    params: dict = {"min_cap": min_cap, "stale": STALE_DAYS, "lim": limit, "off": offset}
    pivot = []
    for i, m in enumerate(metrics):
        params[f"m{i}"] = m
        pivot.append(f"argMaxIf(value, {queries.LATEST}, metric = {{m{i}:String}}) AS c{i}")
    conds = [f"{col['market_cap']} >= {{min_cap:Float64}}"]
    for j, (m, op, val) in enumerate(filters):
        params[f"v{j}"] = val
        conds.append(f"{col[m]} {SCREEN_OPS[op]} {{v{j}:Float64}}")
    if sector:
        params["sector"] = sector
        conds.append("l.sector = {sector:String}")
    in_list = ", ".join(f"{{m{i}:String}}" for i in range(len(metrics)))
    out_cols = ", ".join(f"v.{col[m]}" for m in metrics)
    sql = _WITH + (
        ", fresh AS (SELECT symbol FROM metric_values WHERE metric = 'market_cap' "
        "      GROUP BY symbol HAVING max(dt) >= today() - {stale:UInt16}) "
        f"SELECT l.symbol, l.name, l.sector, count() OVER () AS total, {out_cols} "
        f"FROM (SELECT symbol, {', '.join(pivot)} FROM metric_values "
        f"      WHERE metric IN ({in_list}) AND {queries._latest_grid()} "
        "        AND symbol IN (SELECT symbol FROM listing) "
        "        AND symbol IN (SELECT symbol FROM fresh) "
        "      GROUP BY symbol) AS v "
        "INNER JOIN listing AS l ON l.symbol = v.symbol "
        f"WHERE {' AND '.join(conds)} "
        f"ORDER BY v.{col[order_by]} {'DESC' if desc else 'ASC'} NULLS LAST "
        "LIMIT {lim:UInt32} OFFSET {off:UInt32}"
    )
    return sql, params, metrics


def sectors() -> tuple[str, dict]:
    """The sectors a screen can be limited to, with how many companies each holds."""
    return (_WITH + "SELECT sector, count() FROM listing WHERE sector != '' "
            "GROUP BY sector ORDER BY count() DESC"), {}


def guidance_changes(days: int, limit: int) -> tuple[str, dict]:
    """Company guidance that states a prior range, newest first."""
    sql = _WITH + (
        "SELECT l.symbol, l.name, g.metric, g.basis, g.scope, g.fiscal_year, g.fiscal_quarter, "
        "       g.unit, g.low, g.high, g.prior_low, g.prior_high, g.filed, g.url "
        "FROM company_guidance AS g FINAL "
        "INNER JOIN listing AS l ON l.cik = g.cik "
        "WHERE g.filed >= today() - {days:UInt16} "
        "  AND (g.prior_low IS NOT NULL OR g.prior_high IS NOT NULL) "
        "ORDER BY g.filed DESC, l.symbol, g.metric LIMIT {lim:UInt32}"
    )
    return sql, {"days": days, "lim": limit}


def recent_releases(days: int, min_cap: float, limit: int) -> tuple[str, dict]:
    """Earnings releases filed in the last `days` days, newest first, one per company."""
    sql = _WITH + (
        "SELECT l.symbol, l.name, r.fiscal_period, r.period_end, r.released_at, r.session, "
        "       r.form, r.accession, r.cik, m.mc "
        "FROM earnings_releases AS r FINAL "
        "INNER JOIN listing AS l ON l.cik = r.cik "
        "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
        "WHERE r.release_date >= today() - {days:UInt16} AND r.release_date <= today() "
        "  AND m.mc >= {min_cap:Float64} "
        "ORDER BY r.released_at DESC LIMIT 1 BY l.symbol "
        "LIMIT {lim:UInt32}"
    )
    return sql, {"days": days, "min_cap": min_cap, "lim": limit}


# ---------------------------------------------------------------- 8-K items

#: Event categories, checked in order; an 8-K can fall into several.
EVENT_TYPES: list[tuple[str, tuple[str, ...]]] = [
    ("warning", ("bankruptcy", "receivership", "delisting", "non-reliance",
                 "certifying accountant", "material impairment")),
    ("deal", ("material definitive agreement", "completion of acquisition",
              "disposition of assets")),
    ("leadership", ("departure of directors", "appointment of certain officers",
                    "election of directors")),
    ("financing", ("direct financial obligation", "unregistered sales of equity",
                   "triggering events")),
    ("shareholders", ("rights of security holders", "articles of incorporation",
                      "vote of security holders")),
    ("earnings", ("results of operations",)),
]

#: Items that accompany almost every 8-K and say nothing on their own.
_BOILERPLATE = ("financial statements and exhibits",)


def split_items(items: str) -> list[str]:
    return [s.strip() for s in re.split(r"\s+·\s+", items or "") if s.strip()]


def classify_items(items: str) -> list[str]:
    """The event categories an 8-K's items belong to; ["other"] when only
    Regulation FD, "Other Events" or exhibits were filed."""
    found: list[str] = []
    for item in split_items(items):
        low = item.lower()
        if any(b in low for b in _BOILERPLATE):
            continue
        for name, keys in EVENT_TYPES:
            if name not in found and any(k in low for k in keys):
                found.append(name)
    return found or ["other"]


def guidance_direction(low: float | None, high: float | None,
                       prior_low: float | None, prior_high: float | None) -> str:
    """"raised", "lowered" or "maintained", comparing range midpoints."""
    def mid(a, b):
        vals = [v for v in (a, b) if v is not None]
        return sum(vals) / len(vals) if vals else None
    now, before = mid(low, high), mid(prior_low, prior_high)
    if now is None or before is None:
        return "maintained"
    if abs(now - before) <= abs(before) * 0.0005:
        return "maintained"
    return "raised" if now > before else "lowered"


def filing_url(cik: int, accession: str) -> str:
    """EDGAR's index page for a filing."""
    return (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{accession.replace('-', '')}/{accession}-index.htm")

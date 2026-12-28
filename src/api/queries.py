"""Parameterized ClickHouse queries for the v1 API.

Pure SQL builders returning (sql, params) with clickhouse-connect `{name:Type}`
placeholders — never string-interpolate user input. Fully unit-testable; the route
handlers pass these to the client.
"""
from __future__ import annotations

import functools
import re
from datetime import date
from typing import NamedTuple

from src import share_classes
from src.ingest import sic_overrides
from src.limits import MAX_EPS
from src.transform import security_lines


#: Share counts, which a split after their filing rescales.
_SHARE_FIELDS = "('shares_diluted', 'shares_basic', 'shares_convertible', 'shares_outstanding')"


@functools.lru_cache(maxsize=1)
def ttm_metrics() -> tuple[str, ...]:
    """Metrics the engine writes a trailing-year (`ttm`) row for: auto-compiled
    and declared TTM by the registry (`compute._is_ttm`). Their latest value is
    read at the trailing year; a window executor's (ROE) quarterly row already
    is one and is read as it stands."""
    import os
    import sys

    eng = os.path.join(os.path.dirname(__file__), "..", "..", "metrics", "engine")
    if eng not in sys.path:
        sys.path.insert(0, eng)
    import compile_sql as C
    import registry as R

    from src.load.compute import _is_ttm

    reg = R.load()
    cache: dict = {}
    return tuple(sorted(m for m in reg.metrics if C.is_compilable(m, reg, cache) and _is_ttm(reg, m)))


def _latest_grid(scope: str | None = None) -> str:
    """Rows a "latest value" reader may take: a TTM metric's trailing year (or
    its filed year), never its single quarter. CRDO's free cash flow read its
    latest quarter, $82.9M, against a filed trailing year of $438.6M.

    `scope` is the reader's symbol condition (`symbol = {symbol:String}`),
    repeated inside the subqueries: unscoped they read every company's newest
    filing date and market cap for a one-symbol request. (snap_market_cap is
    not a substitute: refreshed every 15 minutes, it trails a valuation
    refresh, and the multiples would vanish until it caught up.)"""
    also = f" AND {scope}" if scope else ""
    names = ", ".join(f"'{m}'" for m in ttm_metrics())
    # A filed year stands in for the trailing year only while it is recent:
    # without a TTM row CRDO's free cash flow read its 2023 fiscal year.
    # And no value is "latest" once it is older than LATEST_MAX_AGE_DAYS. A
    # company that stops tagging a line keeps filing, but the metric built on it
    # stops: Northrop moved its cost of sales to custom tags in 2025 and its
    # last computable gross margin, from 2024, was served as current — one of
    # 2,698 such values the weekly audit counted. Unknown reads as "—".
    #
    # Nor is a value latest once the company has newer figures the metric could
    # not be built from. A multiple is current only at the company's newest
    # valuation date: VIAV's P/E stopped when its trailing EPS turned negative
    # and its last one, 308 in January, was served beside a November market
    # cap. A ratio from the filings is current only at the company's newest
    # date on its own grid: FLNC's interest coverage stopped a year before its
    # latest quarter. 2,873 multiples and 11,930 such ratios were served so.
    # And NaN, stored where a ratio has no meaning (ARM's debt to equity with
    # no borrowings), is no value at all.
    fund = ", ".join(f"'{m}'" for m in filing_metrics())
    # An earnings release (an 8-K) files a quarter's headline lines weeks
    # before its 10-Q files the rest. Its date is no newest date of the grid
    # until the 10-Q comes or RELEASE_GRACE_DAYS pass: CoreWeave's release for
    # 30 September carried no debt line, the June total debt ($35,551M) was
    # read as stale, and its December annual ($21,373M) was served. The
    # release's own lines stand at its date.
    release = _release_only_dates(also)
    val = ", ".join(f"'{m}'" for m in price_multiples())
    #
    # And a filed year stands in for no trailing year that is stored as not
    # meaningful (NaN) and newer: CleanSpark's net debt / EBITDA read 1.17 for
    # fiscal 2025 while every trailing year since had negative EBITDA, and
    # Cipher's FCF margin -311% for 2025 against an out-of-range -2,100% now.
    return (f"((metric NOT IN ({names}) OR period_type = 'ttm' "
            f"OR (period_type = 'annual' AND dt >= today() - {ANNUAL_MAX_AGE_DAYS} "
            f"AND (symbol, metric) NOT IN (SELECT symbol, metric FROM metric_values "
            f"WHERE metric IN ({names}) AND period_type IN ('ttm', 'annual') "
            f"AND dt >= today() - {ANNUAL_MAX_AGE_DAYS}{also} GROUP BY metric, symbol "
            "HAVING NOT isFinite(argMax(value, (dt, period_type = 'ttm')))))) "
            f"AND dt >= today() - {LATEST_MAX_AGE_DAYS} AND isFinite(value) "
            f"AND (metric NOT IN ({fund}) OR (symbol, period_type, dt) IN ("
            f"SELECT symbol, period_type, max(dt) FROM metric_values WHERE metric IN ({fund}) "
            f"AND dt >= today() - {LATEST_MAX_AGE_DAYS} AND (symbol, dt) NOT IN ({release})"
            f"{also} GROUP BY symbol, period_type) OR (symbol, dt) IN ({release})) "
            f"AND (metric NOT IN ({val}) OR (symbol, dt) IN ("
            f"SELECT symbol, max(dt) FROM metric_values WHERE metric = 'market_cap'{also} "
            "GROUP BY symbol) "
            "OR symbol NOT IN (SELECT symbol FROM metric_values WHERE metric = 'market_cap'"
            f"{also})))"
            f" AND {_due_13f()}")


def _release_only_dates(also: str = "") -> str:
    """(symbol, period end) pairs filed so far only by an earnings release
    (lines tagged '8-K:<accession>'), first filed within RELEASE_GRACE_DAYS.
    A 6-K is a foreign filer's interim report itself, not a forerunner."""
    return (f"SELECT symbol, period_end FROM financials_std "
            f"WHERE period_end >= today() - {RELEASE_WINDOW_DAYS}{also} "
            "GROUP BY symbol, period_end "
            "HAVING min(startsWith(tag, '8-K:')) = 1 "
            f"AND min(filed) > today() - {RELEASE_GRACE_DAYS}")


def _due_13f() -> str:
    """No 13F quarter is served before its filings are due: 30 September 2026's
    ownership, computed on its early filers, read MU at 5.4% against ~79%."""
    from metrics.engine.executors import THIRTEEN_F_DUE_DAYS

    names = ", ".join(f"'{m}'" for m in thirteen_f_metrics())
    return f"(metric NOT IN ({names}) OR dt <= today() - {THIRTEEN_F_DUE_DAYS})"


@functools.lru_cache(maxsize=1)
def thirteen_f_metrics() -> tuple[str, ...]:
    return tuple(sorted(m for m, x in _registry().metrics.items()
                        if (x.raw or {}).get("category") == "institutional"))


#: Categories of metrics built from the filings alone; their latest value must
#: sit on the company's newest date of its grid (see `_latest_grid`).
FILING_CATEGORIES = ("balance_sheet", "capital_allocation", "cash_flow", "efficiency", "growth",
                     "income_statement", "profitability", "quality", "stability")


def _registry():
    import os
    import sys

    eng = os.path.join(os.path.dirname(__file__), "..", "..", "metrics", "engine")
    if eng not in sys.path:
        sys.path.insert(0, eng)
    import registry as R

    return R.load()


@functools.lru_cache(maxsize=1)
def filing_metrics() -> tuple[str, ...]:
    return tuple(sorted(m for m, x in _registry().metrics.items()
                        if (x.raw or {}).get("category") in FILING_CATEGORIES))


@functools.lru_cache(maxsize=1)
def price_multiples() -> tuple[str, ...]:
    """Valuation metrics other than the market cap itself: each is current only
    at the company's newest market-cap date."""
    return tuple(sorted(m for m, x in _registry().metrics.items()
                        if (x.raw or {}).get("category") == "valuation" and m != "market_cap"))


#: How old a filed year may be and still stand in for a TTM metric's latest value.
ANNUAL_MAX_AGE_DAYS = 550

#: How old any value may be and still be read as a metric's latest. A filing
#: quarter plus a late 10-K and some slack: about six quarters.
LATEST_MAX_AGE_DAYS = 550

#: How long an earnings release's date waits for its 10-Q or 10-K before it
#: counts as the company's newest quarter. A 10-Q is due 40-45 days after the
#: quarter, but a 10-K up to 90: of 4,911 releases, 86 waited more than 45
#: days, 80 of them for a December 10-K.
RELEASE_GRACE_DAYS = 95

#: The period ends a release-only date is looked for in: a release is filed
#: within a quarter of its period end, and counts after RELEASE_GRACE_DAYS.
RELEASE_WINDOW_DAYS = 200

#: The order "latest" means: the newest date, and at one date the trailing
#: year before the filed year (a year end carries both).
LATEST = "(dt, period_type = 'ttm')"


#: The condition that keeps the price-derived daily grid out of a reader's rows
#: (licensing.daily_grid_withheld).
NO_DAILY = " AND period_type != 'daily'"


def metric_series(symbol: str, metric: str, since: str | None = None,
                  period_type: str | None = None, no_daily: bool = False) -> tuple[str, dict]:
    """One metric's history for a symbol.

    `metric_values` holds a metric on several grids at once — the same id can
    carry quarterly rows, annual rows, and (for price-derived metrics) a daily
    row per trading day. Without `period_type` the series interleaves them,
    which reads as a company reporting twice in one quarter. Callers that want
    a coherent series pass the grid they mean; the parameter stays optional so
    an exploratory caller can still see everything, and every point carries its
    own `period_type` either way.
    """
    params = {"symbol": symbol.upper(), "metric": metric}
    floor = ""
    if since:
        floor = " AND dt >= {since:Date}"
        params["since"] = since
    grid = ""
    if period_type:
        grid = " AND period_type = {ptype:String}"
        params["ptype"] = period_type
    if no_daily:
        grid += NO_DAILY
    # One point per date and grid, the newest written: a symbol-scoped
    # metrics run rewrites the ownership family for every symbol without
    # merging the table, and until a merge the old row stands beside the new.
    sql = ("SELECT dt, argMax(value, ingested_at) AS value, period_type FROM metric_values "
           "WHERE symbol = {symbol:String} AND metric = {metric:String}"
           f"{floor}{grid} AND {_due_13f()} GROUP BY dt, period_type ORDER BY dt, period_type")
    return sql, params


def _own_class(sql: str, symbols: list[str]) -> str:
    """`sql` with the filed `value` it takes put on the class asked for, where
    one of `symbols` has classes of unequal worth (Berkshire); else as it is."""
    if not any(share_classes.converts(s) for s in symbols):
        return sql
    return share_classes.from_table(sql.replace("argMax(value, filed)",
                                                f"argMax({share_classes.own_value()}, filed)")
                                    .replace("toNullable(value)", f"toNullable({share_classes.own_value()})"))


def _plausible_eps(expr: str) -> str:
    return f"if(abs({expr}) > {MAX_EPS}, NULL, {expr})"


def statements(symbol: str, statement: str, period_type: str,
               since: str | None = None) -> tuple[str, dict]:
    params = {"symbol": symbol.upper(), "statement": statement, "ptype": period_type}
    floor = ""
    if since:
        floor = " AND period_end >= {since:Date}"
        params["since"] = since
    # One value per period and field: the one from the most recent filing.
    #
    # financials_std deliberately keeps every filing's version of a figure —
    # Broadcom's quarter to 2025-08-03 sits there twice, from its own 10-Q and
    # from the comparative column of the 10-Q a year later — because that is
    # what point-in-time history needs. But a statement is a statement: serving
    # both returned 8,200 period-field pairs twice across the platform, left each
    # consumer to pick one, and where a later filing restated the number, the
    # pick was whichever row happened to arrive last.
    #
    # And only periods that carry the statement's own lines. A stray fact —
    # Realty Income's January-only buyback total — used to arrive as a period
    # of its own between two real quarters, and every consumer summing four
    # consecutive quarters found a gap there. The normaliser no longer makes
    # such periods; this keeps the ones already stored from being served.
    anchors = _STATEMENT_ANCHORS.get(statement)
    anchored = ""
    if anchors:
        anchored = (" AND period_end IN (SELECT period_end FROM financials_std "
                    "WHERE symbol = {symbol:String} AND statement = {statement:String} "
                    "AND period_type = {ptype:String} AND field IN {anchors:Array(String)})")
        params["anchors"] = anchors
    # Per-share figures and share counts on today's share basis. NVIDIA's
    # fiscal 2022 diluted count was filed as 2.54bn, before its 10-for-1 split;
    # fiscal 2023's, restated in a post-split 10-K, as 25.07bn. Served as filed
    # they chart a tenfold jump in shares that never happened. A split after the
    # filing that supplied the served value is applied; one before it is already
    # in the number (see `earnings` for the same rule).
    # Only splits in effect, as /fundamentals: one recorded for a later date is
    # not yet in the price /ratios multiplies these counts by.
    sql = ("WITH (SELECT groupArray((dt, amount)) FROM corporate_actions FINAL "
           "      WHERE symbol = {symbol:String} AND kind = 'split' AND amount > 0 "
           "      AND dt <= today()) AS splits "
           "SELECT period_end, field, multiIf("
           "  field IN ('eps_diluted', 'eps_basic'), v / factor, "
           f"  field IN {_SHARE_FIELDS}, v * factor, v) AS value, "
           "  first_filed "
           "FROM (SELECT period_end, field, v, first_filed, "
           "        if(empty(arrayFilter(x -> x.1 > last_filed, splits)), 1, "
           "           arrayProduct(arrayMap(x -> x.2, arrayFilter(x -> x.1 > last_filed, splits))))"
           "        AS factor "
           # first_filed: when the figure became public, from the filing that
           # first reported it. A chart of what was known when must step there,
           # not at the period end, which is weeks before anyone could see it.
           "      FROM (SELECT period_end, field, argMax(value, filed) AS v, max(filed) AS last_filed, "
           "                   min(first_filed) AS first_filed "
           "            FROM financials_std FINAL "
           "            WHERE symbol = {symbol:String} AND statement = {statement:String} "
           "            AND period_type = {ptype:String}"
           f"{floor}{anchored} GROUP BY period_end, field)) "
           f"WHERE NOT (field IN ('eps_diluted', 'eps_basic') AND abs(v / factor) > {MAX_EPS}) "
           "ORDER BY period_end DESC, field")
    return _own_class(sql, [symbol]), params


def fundamentals(symbols: list[str], fields: list[str]) -> tuple[str, dict]:
    """(symbol, field, period_type, period_end, value, first_filed) for the last
    ~3.5 years, the newest filing's value of each, for `/v1/fundamentals`.

    Share counts on today's share basis, as `statements` serves them: the
    caller multiplies them by the live price. Served as filed, CrowdStrike's
    4-for-1 of July 2026 would have read a quarter of its market value and four
    times its EPS until the September 10-Q. A split already in effect counts,
    one recorded for a later date does not: the price has not moved yet."""
    sql = ("SELECT g.symbol, field, period_type, period_end, "
           f"  if(field IN {_SHARE_FIELDS}, "
           "     v * if(empty(arrayFilter(x -> x.1 > last_filed AND x.1 <= today(), s.splits)), 1, "
           "            arrayProduct(arrayMap(x -> x.2, "
           "              arrayFilter(x -> x.1 > last_filed AND x.1 <= today(), s.splits)))), v), "
           "  first_filed "
           "FROM (SELECT symbol, field, period_type, period_end, argMax(value, filed) AS v, "
           "             max(filed) AS last_filed, min(first_filed) AS first_filed "
           "      FROM financials_std FINAL WHERE symbol IN {syms:Array(String)} "
           "      AND field IN {fields:Array(String)} AND period_end >= today() - 1300 "
           "      GROUP BY symbol, field, period_type, period_end) AS g "
           "LEFT JOIN (SELECT symbol, groupArray((dt, amount)) AS splits FROM corporate_actions FINAL "
           "           WHERE symbol IN {syms:Array(String)} AND kind = 'split' AND amount > 0 "
           "           GROUP BY symbol) AS s ON s.symbol = g.symbol")
    return _own_class(sql, symbols), {"syms": [x.upper() for x in symbols], "fields": list(fields)}


#: The lines that make a period a statement rather than a stray fact.
_STATEMENT_ANCHORS = {
    "income": ["revenue", "net_income", "operating_income", "pretax_income"],
    "cashflow": ["operating_cash_flow", "investing_cash_flow"],
    "balance": ["total_assets", "stockholders_equity", "cash_and_equivalents"],
}


#: Bar tables and the sources each holds. `eod_bars` carries vendor feeds;
#: IEX's redistributable bars have a table of their own because sharing the
#: (symbol, dt) key would let one replace the other (ddl/029_eod_bars_iex.sql).
_BAR_TABLES = (("eod_bars", None), ("eod_bars_iex", "iex"))
_BAR_COLS = "dt, open, high, low, close, volume, adj_close, source"


def _bars(where: str, sources: list[str] | None) -> str:
    """The bar relation a caller may read, filtered by `where` in every branch.

    `None` (internal, unrestricted) reads the vendor bars only: they are the
    consolidated close, and IEX's single-venue close beside them would put two
    prices on one day. A source list reads each table holding any of them,
    licence-filtered in SQL.
    """
    if sources is None:
        return f"(SELECT {_BAR_COLS} FROM eod_bars FINAL WHERE {where})"
    branches = []
    for table, only in _BAR_TABLES:
        if only is not None and only not in sources:
            continue
        if only is None and not [s for s in sources if s != "iex"]:
            continue
        branches.append(f"SELECT {_BAR_COLS} FROM {table} FINAL WHERE {where} "
                        "AND source IN {sources:Array(String)}")
    if not branches:  # [] or nothing held: an empty but well-formed relation
        branches.append(f"SELECT {_BAR_COLS} FROM eod_bars FINAL WHERE {where} "
                        "AND source IN {sources:Array(String)}")
    return "(" + " UNION ALL ".join(branches) + ")"


def eod(symbol: str, frm: str, to: str, since: str | None = None,
        sources: list[str] | None = None) -> tuple[str, dict]:
    """EOD bars in a date range.

    `sources` restricts the query to feeds the caller is licensed to receive
    (see `api/licensing.py`). The filter is applied in SQL rather than after the
    fetch so unlicensed rows never leave the database — an unlicensed byte that
    reaches the API process is already further than it should have travelled.
    An empty list is a real restriction meaning "nothing is servable", not a
    missing argument; `None` means no restriction.
    """
    # history windowing: clamp the start to the plan's floor
    if since and since > frm:
        frm = since
    params = {"symbol": symbol.upper(), "frm": frm, "to": to}
    if sources is not None:
        params["sources"] = sources
    where = "symbol = {symbol:String} AND dt >= {frm:Date} AND dt <= {to:Date}"
    sql = f"SELECT {_BAR_COLS} FROM {_bars(where, sources)} ORDER BY dt"
    return sql, params


def latest_close(symbol: str, sources: list[str] | None = None) -> tuple[str, dict]:
    """The latest close the caller may receive, and where it came from."""
    params: dict = {"symbol": symbol.upper()}
    if sources is not None:
        params["sources"] = sources
    where = "symbol = {symbol:String} AND close > 0"
    return (f"SELECT dt, close, source FROM {_bars(where, sources)} "
            "ORDER BY dt DESC LIMIT 1"), params


def latest_mark(symbol: str) -> tuple[str, dict]:
    """The latest 13F-derived price mark: public domain, so any key may have it."""
    return ("SELECT dt, close, 'price_marks' FROM price_marks FINAL "
            "WHERE symbol = {symbol:String} AND close > 0 ORDER BY dt DESC LIMIT 1"), \
        {"symbol": symbol.upper()}


def eod_withheld_count(symbol: str, frm: str, to: str, since: str | None = None,
                       sources: list[str] | None = None) -> tuple[str, dict]:
    """How many bars in the range the caller's licence excludes.

    Reported rather than silently dropped: an empty `bars` list otherwise reads
    as "no coverage for this symbol", which misstates what we hold.
    """
    if since and since > frm:
        frm = since
    sql = (
        "SELECT count() FROM eod_bars FINAL "
        "WHERE symbol = {symbol:String} AND dt >= {frm:Date} AND dt <= {to:Date} "
        "AND source NOT IN {sources:Array(String)}"
    )
    return sql, {"symbol": symbol.upper(), "frm": frm, "to": to,
                 "sources": sources or []}


def latest_metric_value(symbol: str, metric: str, no_daily: bool = False) -> tuple[str, dict]:
    """The most recent value of a metric for a symbol (for /explain)."""
    sql = (
        "SELECT dt, value, period_type FROM metric_values "
        "WHERE symbol = {symbol:String} AND metric = {metric:String} "
        f"AND {_latest_grid('symbol = {symbol:String}')}{NO_DAILY if no_daily else ''} "
        "ORDER BY dt DESC, period_type = 'ttm' DESC LIMIT 1"
    )
    return sql, {"symbol": symbol.upper(), "metric": metric}


def metric_value_at(symbol: str, metric: str, dt: str,
                    period_type: str | None = None, no_daily: bool = False) -> tuple[str, dict]:
    """A metric's value on one date (for /explain on a chart point): the point
    a chart drew, not the latest one."""
    params = {"symbol": symbol.upper(), "metric": metric, "dt": dt}
    grid = ""
    if period_type:
        grid = " AND period_type = {pt:String}"
        params["pt"] = period_type
    if no_daily:
        grid += NO_DAILY
    return ("SELECT dt, argMax(value, ingested_at), period_type FROM metric_values "
            "WHERE symbol = {symbol:String} AND metric = {metric:String} AND dt = {dt:Date}"
            f"{grid} GROUP BY dt, period_type ORDER BY period_type LIMIT 1"), params


def fact_provenance(symbol: str, fields: list[str], as_of: str | None = None,
                    period_end: str | None = None,
                    period_type: str = "quarterly") -> tuple[str, dict]:
    """Latest-filed value of each standardized fact behind a metric, with the source
    us-gaap tag and filing date. `as_of` restricts to periods at/before a date;
    `period_end` to exactly one period, on the `period_type` grid."""
    params: dict = {"symbol": symbol.upper(), "fields": fields, "ptype": period_type}
    cutoff = ""
    if period_end:
        cutoff = " AND period_end = {period_end:Date}"
        params["period_end"] = period_end
    elif as_of:
        cutoff = " AND period_end <= {as_of:Date}"
        params["as_of"] = as_of
    # NB: alias the max() as `filed_at`, not `filed` — an alias shadowing the column
    # makes ClickHouse read the sibling argMax(..., filed) as a nested aggregate.
    sql = (
        "SELECT field, argMax(value, filed) AS value, period_end, "
        "max(filed) AS filed_at, argMax(tag, filed) AS tag, argMax(cik, filed) AS cik "
        "FROM financials_std "
        "WHERE symbol = {symbol:String} AND field IN {fields:Array(String)} "
        f"AND period_type = {{ptype:String}}{cutoff} "
        "GROUP BY field, period_end "
        "ORDER BY period_end DESC, field "
        "LIMIT {lim:UInt32}"
    )
    params["lim"] = max(len(fields), 1) * 4
    return sql, params


def rank(metric: str, limit: int = 50, offset: int = 0, desc: bool = True,
         no_daily: bool = False) -> tuple[str, dict]:
    """Symbols ranked by a metric's latest value (argMax over dt)."""
    order = "DESC" if desc else "ASC"
    sql = (
        f"SELECT symbol, argMax(value, {LATEST}) AS v FROM metric_values "
        f"WHERE metric = {{metric:String}} AND {_latest_grid()}{NO_DAILY if no_daily else ''} "
        # Common stock only, as in the screen: a bank's preferreds share its
        # filings and took places of their own in every ranking.
        f"AND symbol NOT IN ({security_lines.NON_COMMON_SQL}) "
        "GROUP BY symbol HAVING isFinite(v) "
        f"ORDER BY v {order} LIMIT {{lim:UInt32}} OFFSET {{off:UInt32}}"
    )
    return sql, {"metric": metric, "lim": limit, "off": offset}


def compare(symbols: list[str], metrics: list[str], no_daily: bool = False) -> tuple[str, dict]:
    """Latest value of each metric for each symbol (a symbol x metric matrix),
    with the date it describes (`d`) and its grid (`pt`): a latest value can be
    a trailing year, a filed year or a quarter, and up to six quarters old."""
    sql = (
        f"SELECT symbol, metric, argMax(value, {LATEST}) AS v, "
        f"toString(argMax(dt, {LATEST})) AS d, argMax(period_type, {LATEST}) AS pt FROM metric_values "
        "WHERE symbol IN {syms:Array(String)} AND metric IN {mets:Array(String)} "
        f"AND {_latest_grid('symbol IN {syms:Array(String)}')}{NO_DAILY if no_daily else ''} "
        "GROUP BY symbol, metric"
    )
    return sql, {"syms": [s.upper() for s in symbols], "mets": metrics}


# op token -> ClickHouse comparison (SQL is built here, never from user text).
SCREEN_OPS = {"gte": ">=", "lte": "<=", "gt": ">", "lt": "<", "eq": "="}


def screen(filters: list[tuple[str, str, float]], order_by: str | None = None,
           desc: bool = True, limit: int = 50, offset: int = 0,
           no_daily: bool = False) -> tuple[str, dict, list[str]]:
    """Screen symbols by AND-ed latest-value filters. `filters` are
    (metric, op_token, value). Returns (sql, params, metric_column_order); result
    rows are (symbol, <value per metric in that order>).

    Metric names are pivoted to positional columns c0..cN so no user string ever
    becomes a SQL identifier; names and thresholds are passed as bound params.
    """
    metrics: list[str] = list(dict.fromkeys(
        [m for m, _, _ in filters] + ([order_by] if order_by else [])))
    col = {m: f"c{i}" for i, m in enumerate(metrics)}
    params: dict = {}

    select_pivot = []
    for i, m in enumerate(metrics):
        params[f"m{i}"] = m
        # Nullable: with no row for a metric, argMaxIf gives the type's default,
        # 0, and a missing figure passed every filter that 0 passes.
        select_pivot.append(f"argMaxIf(toNullable(value), {LATEST}, metric = {{m{i}:String}}) AS c{i}")

    conds = []
    for j, (m, op, val) in enumerate(filters):
        params[f"v{j}"] = val
        conds.append(f"{col[m]} {SCREEN_OPS[op]} {{v{j}:Float64}}")

    in_list = ", ".join(f"{{m{i}:String}}" for i in range(len(metrics)))
    out_cols = ", ".join(col[m] for m in metrics)
    order_col = col[order_by] if order_by else col[filters[0][0]]
    params["lim"] = limit
    params["off"] = offset
    sql = (
        f"SELECT symbol, {out_cols} FROM ("
        f"SELECT symbol, {', '.join(select_pivot)} FROM metric_values "
        f"WHERE metric IN ({in_list}) AND {_latest_grid()}{NO_DAILY if no_daily else ''} "
        # Common stock only: an issuer's preferreds and notes share its
        # filings, so they passed every fundamental filter beside it.
        f"  AND symbol NOT IN ({security_lines.NON_COMMON_SQL}) "
        "GROUP BY symbol) "
        f"WHERE {' AND '.join(conds)} "
        f"ORDER BY {order_col} {'DESC' if desc else 'ASC'} "
        f"LIMIT {{lim:UInt32}} OFFSET {{off:UInt32}}"
    )
    return sql, params, metrics


#: A stock's settled 13F quarter (`reported`), the one before it (`prior`),
#: each filer's position in both (`pos`, only filers that reported both) and
#: the split between them (`split`). A filing read again keeps its date, so the
#: later read wins a tie: 2,440 positions differed by it after the restatement
#: repair of December 2026.
_QUARTER_ON_QUARTER = (
    "WITH q AS ("
    "    SELECT period_end, count(DISTINCT holder_cik) AS filers "
    "    FROM institutional_holdings WHERE symbol = {symbol:String} "
    "    GROUP BY period_end ORDER BY period_end DESC LIMIT 8"
    "), reported AS ("
    "    SELECT max(period_end) FROM q "
    "    WHERE filers >= (SELECT max(filers) FROM q) / 2"
    "), prior AS ("
    "    SELECT max(period_end) FROM q WHERE period_end < (SELECT * FROM reported)"
    "), filed_both AS ("
    # Each quarter's filers, from a snapshot keyed by quarter: the holdings
    # table's key starts with the symbol, so asking it which filers
    # reported a quarter read the whole table. One that listed no shares
    # (Norges Bank, September 2026) reported nothing to compare.
    "    SELECT holder_cik FROM snap_13f_reporters "
    "    WHERE period_end IN ((SELECT * FROM reported), (SELECT * FROM prior)) "
    "    GROUP BY holder_cik HAVING uniqExact(period_end) = 2"
    "), pos AS ("
    "    SELECT holder_cik, period_end, argMax(holder_name, (filed, ingested_at)) AS nm, "
    "           argMax(shares, (filed, ingested_at)) AS sh "
    "    FROM institutional_holdings "
    "    WHERE symbol = {symbol:String} "
    "    AND period_end IN ((SELECT * FROM reported), (SELECT * FROM prior)) "
    "    AND holder_cik IN (SELECT holder_cik FROM filed_both) "
    "    GROUP BY holder_cik, period_end"
    "), med AS ("
    # A split between the quarters multiplies every count: the median
    # holder's change says whether a recorded one fell here (as
    # `_SPLIT_STEP` in metrics/engine/executors.py).
    "    SELECT quantileExact(0.5)(n / b) AS m FROM ("
    "        SELECT sumIf(sh, period_end = (SELECT * FROM reported)) AS n, "
    "               sumIf(sh, period_end = (SELECT * FROM prior)) AS b "
    "        FROM pos GROUP BY holder_cik HAVING n > 0 AND b > 0)"
    "), split AS ("
    "    SELECT if(count() = 0, 1, argMin(amount, abs(log((SELECT m FROM med) / amount)))) AS k "
    "    FROM corporate_actions FINAL "
    "    WHERE symbol = {symbol:String} AND kind = 'split' AND amount > 0 "
    "    AND dt BETWEEN (SELECT * FROM prior) - 130 AND (SELECT * FROM reported) + 130 "
    "    AND abs(log((SELECT m FROM med) / amount)) < abs(log((SELECT m FROM med)))"
    ") "
)


def holders(symbol: str, limit: int = 25) -> tuple[str, dict]:
    """The latest reported quarter's largest institutional holders.

    Aggregated per filer rather than selected raw, for two reasons that both
    produce a wrong answer otherwise:

    - The table is a ReplacingMergeTree, and its dedup happens on a background
      merge that may not have run. Re-ingesting one filing on three days put
      three identical Berkshire rows in front of a caller asking for Apple's top
      holders. A query must not depend on merge timing.
    - A 13F/A amends an earlier filing for the same quarter. `argMax(..., filed)`
      makes the newest filing win, which is what "what do they hold" means; the
      raw rows would show the original and the amendment side by side.

    Grouping is on `holder_cik` alone — the same filer spells its own name
    differently across filings, and two spellings are not two holders.

    "Latest quarter" is not `max(period_end)`. Filings for a quarter arrive over
    45+ days and our own ingest lags further, so the newest quarter present is
    always a thin slice of early filers — Apple's newest quarter held 244 of the
    6,013 filers the quarter before it. Reporting that as the holder list would
    show a handful of small managers as the largest holders. The newest quarter
    carrying at least half the filers of its neighbours is the newest one that
    means anything; the order-of-magnitude gap between a settled quarter and an
    in-progress one makes the halfway mark a wide margin rather than a fine one.

    Ranked by shares, not reported value: a filer's value can be off by a unit.
    Banque Cantonale Vaudoise reported 8,907 CRDO shares at $2.42bn and ranked
    second, above Vanguard's 8.2M shares. Within one stock and quarter every
    filer's value per share is the same price, so a value more than 10x off the
    quarter's median is restated at shares x that median.

    `portfolio_pct` is the position in the filer's own reported book: both from
    its filing, so a filer's unit cancels out. `shares_prior` is its count a
    quarter earlier on this quarter's share basis: 0 where it reported that
    quarter without the stock, null where it did not report it (see
    `holder_changes`).
    """
    sql = (
        _QUARTER_ON_QUARTER.rstrip() + ", per_filer AS ("
        "    SELECT argMax(holder_name, (filed, ingested_at)) AS holder_name, holder_cik, "
        "           argMax(shares, (filed, ingested_at)) AS shares, "
        "           argMax(value, (filed, ingested_at)) AS reported_value "
        "    FROM institutional_holdings "
        "    WHERE symbol = {symbol:String} "
        "    AND period_end = (SELECT * FROM reported) "
        "    GROUP BY holder_cik"
        "), px AS ("
        "    SELECT median(reported_value / shares) AS p FROM per_filer WHERE shares > 0"
        "), largest AS ("
        "    SELECT * FROM per_filer ORDER BY shares DESC, holder_cik LIMIT {lim:UInt32}"
        "), book AS ("
        "    SELECT holder_cik, sum(v) AS total FROM ("
        "        SELECT holder_cik, symbol, argMax(value, (filed, ingested_at)) AS v "
        "        FROM institutional_holdings "
        "        WHERE period_end = (SELECT * FROM reported) "
        "        AND holder_cik IN (SELECT holder_cik FROM largest) "
        "        GROUP BY holder_cik, symbol) "
        "    GROUP BY holder_cik"
        "), before AS ("
        "    SELECT holder_cik, sumIf(sh, period_end = (SELECT * FROM prior)) * (SELECT k FROM split) AS shares_prior "
        "    FROM pos GROUP BY holder_cik"
        ") "
        "SELECT largest.holder_name AS holder_name, largest.holder_cik AS holder_cik, largest.shares AS shares, "
        "       if(largest.shares > 0 AND (largest.reported_value / largest.shares > 10 * (SELECT p FROM px) "
        "                              OR largest.reported_value / largest.shares < (SELECT p FROM px) / 10), "
        "          largest.shares * (SELECT p FROM px), largest.reported_value) AS value, "
        "       if(book.total > 0, 100 * largest.reported_value / book.total, NULL) AS portfolio_pct, "
        # `pos` holds every filer of both quarters that has the stock in either.
        "       if(before.holder_cik = 0, NULL, before.shares_prior) AS shares_prior, "
        "       (SELECT * FROM reported) AS period, "
        "       (SELECT if(count() = 0, NULL, max(period_end)) FROM q "
        "        WHERE period_end < (SELECT * FROM reported)) AS prior_period, "
        "       (SELECT countIf(shares > 0) FROM per_filer) AS filers "
        "FROM largest LEFT JOIN book ON book.holder_cik = largest.holder_cik "
        "LEFT JOIN before ON before.holder_cik = largest.holder_cik "
        "ORDER BY shares DESC, holder_cik"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit}


#: Vanguard 500 Index Fund's N-PORT series: its holdings are the S&P 500's
#: constituents (505 share classes at June 2026), from an SEC filing rather
#: than the index provider's licensed list.
SP500_FUND_SERIES = "S000002839"


def flow_benchmark(metric: str = "institutional_net_flow_pct", min_members: int = 400) -> tuple[str, dict]:
    """The S&P 500's median and middle half of `metric` in the newest quarter at
    least `min_members` constituents have a value for: the latest quarter's 13F
    deadline is 45 days out and the bulk windows lag, so a quarter still filling
    up would be judged on its early filers. Constituents are the latest N-PORT
    holdings of the Vanguard 500 Index Fund; each company's newest row wins."""
    sql = (
        "WITH members AS ("
        "    SELECT DISTINCT holding_ticker AS symbol, period_end AS as_of FROM etf_holdings "
        "    WHERE fund_series_id = {series:String} AND holding_ticker != '' "
        "    AND period_end = (SELECT max(period_end) FROM etf_holdings WHERE fund_series_id = {series:String})"
        "), v AS ("
        "    SELECT symbol, dt, argMax(value, ingested_at) AS value FROM metric_values "
        "    WHERE metric = {metric:String} AND period_type = 'quarterly' "
        "    AND symbol IN (SELECT symbol FROM members) "
        "    GROUP BY symbol, dt"
        "), q AS ("
        "    SELECT dt FROM v GROUP BY dt HAVING count() >= {min_members:UInt32} ORDER BY dt DESC LIMIT 1"
        ") "
        "SELECT (SELECT dt FROM q) AS period, (SELECT any(as_of) FROM members) AS as_of, count() AS n, "
        "       median(value), quantile(0.25)(value), quantile(0.75)(value) "
        "FROM v WHERE dt = (SELECT dt FROM q)"
    )
    return sql, {"series": SP500_FUND_SERIES, "metric": metric, "min_members": min_members}


def holder_changes(symbol: str, direction: str = "up", limit: int = 3) -> tuple[str, dict]:
    """The institutions that added (`up`) or cut (`down`) the most shares
    between a company's settled quarter and the one before it.

    The quarter is chosen as `holders` chooses it, so the names agree with the
    holder list and with `institutional_net_flow`, which sums the same rows.
    Each filer's newest filing for a quarter wins (a 13F/A replaces what it
    amends), and a filer is one CIK however it spells itself.

    Only filers that reported a 13F for both quarters are compared. Some file
    every other quarter (Norges Bank files for June and December), so against
    a quarter it skipped its 190M Apple shares read as a new position, and in
    the quarter it skips they would read as a sale. A filer whose report for
    the newest quarter has not arrived yet is likewise left out, rather than
    named as having sold everything.

    The prior quarter's counts are on this one's share basis: a 10-for-1 split
    otherwise names every holder as a buyer of nine times its position.
    """
    order = "DESC" if direction == "up" else "ASC"
    sql = (
        _QUARTER_ON_QUARTER +
        "SELECT argMax(nm, period_end) AS name, holder_cik, "
        "       sumIf(sh, period_end = (SELECT * FROM reported)) AS shares_now, "
        "       sumIf(sh, period_end = (SELECT * FROM prior)) * (SELECT k FROM split) AS shares_prior, "
        "       countIf(period_end = (SELECT * FROM reported)) > 0 AS held_now, "
        "       countIf(period_end = (SELECT * FROM prior)) > 0 AS held_prior, "
        "       (SELECT * FROM reported) AS period, (SELECT * FROM prior) AS prior_period "
        "FROM pos GROUP BY holder_cik "
        "HAVING shares_now != shares_prior "
        f"ORDER BY shares_now - shares_prior {order} LIMIT {{lim:UInt32}}"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit}


def sentiment_components(symbol: str, days: int = 400) -> tuple[str, dict]:
    """Every per-stock sentiment input we hold, on one timeline.

    Price measures come from `price_analytics` and options measures from
    `options_sentiment` — both non-redistributable, and separate from
    `metric_values` for exactly that reason. They also sit on different
    histories: RSI or 52-week position can be recomputed
    for any past date from `eod_bars`, while an option chain is a snapshot that
    only exists from the day we started capturing it. A FULL OUTER JOIN keeps both
    on one date axis and lets the caller see exactly where each side begins,
    rather than implying the shorter one was flat before it started.
    """
    metrics = ("rsi_14", "volatility_30d", "volatility_1y", "pct_off_52w_high",
               "pct_above_52w_low", "price_vs_sma_50", "price_vs_sma_200",
               "momentum_12_1", "return_1m", "return_3m", "avg_dollar_volume_30d")
    ids = ", ".join(f"'{m}'" for m in metrics)
    sql = (
        "WITH px AS ("
        # price_analytics, NOT metric_values. These metrics need daily bars and
        # so cannot be computed from the 24 quarterly marks behind metric_values
        # — they live in a separate table precisely because that table is
        # redistributable and these are not. Reading the wrong one returns a
        # column of nulls forever, which is what this endpoint did on its first
        # day: coverage reported price=0 with the data sitting one table away.
        f"    SELECT dt, metric, argMax(value, ingested_at) AS v FROM price_analytics FINAL "
        f"    WHERE symbol = {{symbol:String}} AND metric IN ({ids}) "
        "      AND dt >= today() - {days:UInt32} "
        "    GROUP BY dt, metric"
        "), pivot AS ("
        "    SELECT dt, "
        # anyIfOrNull, not anyIf: with no matching row `anyIf` returns the type's
        # zero, and an RSI of 0.0 reads as maximum oversold — the strongest fear
        # signal there is — when it means "not measured". A gap must stay a gap.
        + ", ".join(f"anyIfOrNull(v, metric = '{m}') AS {m}" for m in metrics)
        + "    FROM px GROUP BY dt"
        "), opt AS ("
        "    SELECT dt, put_call_volume, put_call_oi, iv_atm_put, iv_atm_call, iv_skew "
        "    FROM options_sentiment FINAL "
        "    WHERE symbol = {symbol:String} AND dt >= today() - {days:UInt32}"
        ") "
        "SELECT dt, "
        + ", ".join(metrics)
        + ", put_call_volume, put_call_oi, iv_atm_put, iv_atm_call, iv_skew "
        "FROM pivot FULL OUTER JOIN opt USING (dt) "
        "ORDER BY dt"
    )
    return sql, {"symbol": symbol.upper(), "days": days}


def revenue_breakdown(symbol: str) -> tuple[str, dict]:
    """A company's revenue splits, newest filing first, each in filing order."""
    return ("SELECT accession, form, filed, label, kind, member, parent, scope, value, tag, "
            "period_start, period_end, toInt32(months), currency, step FROM revenue_breakdown FINAL "
            "WHERE cik IN (SELECT cik FROM company_profiles WHERE symbol = {symbol:String}) "
            "AND filed >= today() - 1200 ORDER BY filed DESC, accession, seq",
            {"symbol": symbol})


def short_interest(symbol: str, since: str | None = None,
                   limit: int = 60) -> tuple[str, dict]:
    """A symbol's short-interest history, newest settlement first.

    Semi-monthly, so 60 rows is about two and a half years — comfortably past
    the free plan's window without paginating.
    """
    params: dict = {"symbol": symbol.upper(), "lim": limit}
    floor = ""
    if since:
        floor = " AND settlement_date >= {since:Date}"
        params["since"] = since
    sql = ("SELECT settlement_date, short_interest, avg_daily_volume, days_to_cover "
           "FROM short_interest FINAL WHERE symbol = {symbol:String}"
           f"{floor} ORDER BY settlement_date DESC LIMIT {{lim:UInt32}}")
    return sql, params


def ratings(symbol: str) -> tuple[str, dict]:
    """Each rating's latest row for a symbol (transform/ratings/run.py)."""
    return ("SELECT rating, as_of, score, prediction, model_version, not_rated_reason, factors "
            "FROM ratings FINAL WHERE symbol = {s:String} ORDER BY rating, as_of DESC LIMIT 1 BY rating",
            {"s": symbol})


def price_marks(symbol: str, since: str | None = None,
                limit: int = 60) -> tuple[str, dict]:
    """A symbol's quarter-end price marks, newest first."""
    params: dict = {"symbol": symbol.upper(), "lim": limit}
    floor = ""
    if since:
        floor = " AND dt >= {since:Date}"
        params["since"] = since
    sql = ("SELECT dt, close, filers, source FROM price_marks FINAL "
           "WHERE symbol = {symbol:String}"
           f"{floor} ORDER BY dt DESC LIMIT {{lim:UInt32}}")
    return sql, params


#: A fund's portfolio is a *series*; its tickers are share classes of it. When a
#: series must be named by one ticker, prefer the exchange-traded class: US
#: mutual-fund classes are conventionally five letters ending in X, ETFs are one
#: to four and do not. The heuristic only picks a label — every class of a series
#: holds the same portfolio, so it cannot pick the wrong holdings.
_ETF_CLASS_RANK = ("if(length(ticker) <= 4 AND NOT endsWith(ticker, 'X'), 0, 1) * 100"
                   " + length(ticker)")

def _latest_period(series: str) -> str:
    """The newest period each fund in `series` (a subquery of series ids) has
    reported. N-PORT files monthly inside a quarterly release, so "latest" is
    per fund and not global. Filtered to the funds asked about, it reads their
    key ranges only; over every fund it was a full-table aggregate joined into
    each fund query (0.8 s idle, 12 s behind a burst of company pages)."""
    return ("SELECT fund_series_id, max(period_end) AS pe FROM etf_holdings "
            f"WHERE fund_series_id IN ({series}) GROUP BY fund_series_id")


def _vehicles(series: str) -> str:
    """The resolved company behind each holding vehicle of the funds in `series`."""
    return ("SELECT fund_series_id, holding_cusip, argMax(company, ingested_at) AS company "
            f"FROM fund_vehicles WHERE fund_series_id IN ({series}) "
            "GROUP BY fund_series_id, holding_cusip")


#: Rows written before positions without a CUSIP had keys of their own carry
#: the filer's placeholder ("N/A", "000000000") and stand for several
#: securities at once.
_NOT_COLLAPSED = "NOT startsWith(h.holding_cusip, 'N/A') AND h.holding_cusip != '000000000'"

#: The fund's series, from any of its share-class tickers.
_SERIES_OF = "SELECT series_id FROM fund_tickers WHERE ticker = {symbol:String}"


def etf_holdings(symbol: str, limit: int = 50) -> tuple[str, dict]:
    """A fund's latest reported equity holdings, largest first.

    Public and private: a venture fund's preferred stock and holding vehicles
    are its portfolio. Cash (money-market funds) is left out; see `fund_cash`.
    A vehicle's company comes from `fund_vehicles` where it has been resolved.
    """
    sql = (
        f"WITH latest AS ({_latest_period(_SERIES_OF)}) "
        "SELECT h.holding_ticker, h.issuer, h.holding_cusip, h.shares, h.value, "
        "       h.pct, h.period_end, h.fund_name, h.asset_cat, h.title, "
        "       h.fair_value_level, h.restricted, h.country, v.company "
        "FROM etf_holdings AS h FINAL "
        "INNER JOIN latest AS l "
        "  ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
        f"LEFT JOIN ({_vehicles(_SERIES_OF)}) AS v "
        "  ON v.fund_series_id = h.fund_series_id AND v.holding_cusip = h.holding_cusip "
        f"WHERE h.fund_series_id IN ({_SERIES_OF}) "
        f"  AND h.asset_cat != 'STIV' AND {_NOT_COLLAPSED} "
        "ORDER BY h.value DESC LIMIT {lim:UInt32}"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit}


def fund_previous_holdings(symbol: str) -> tuple[str, dict]:
    """A fund's positions at the period before its latest: what a venture
    fund's re-marks are read against, since N-PORT is where they are published."""
    sql = (
        f"WITH latest AS ({_latest_period(_SERIES_OF)}), "
        "prev AS (SELECT p.fund_series_id, max(p.period_end) AS pe FROM etf_holdings AS p "
        "         INNER JOIN latest AS l ON l.fund_series_id = p.fund_series_id "
        f"         WHERE p.fund_series_id IN ({_SERIES_OF}) AND p.period_end < l.pe "
        "         GROUP BY p.fund_series_id) "
        "SELECT h.holding_cusip, h.issuer, h.title, h.value, h.shares, h.period_end, v.company "
        "FROM etf_holdings AS h FINAL "
        "INNER JOIN prev AS q ON q.fund_series_id = h.fund_series_id AND q.pe = h.period_end "
        f"LEFT JOIN ({_vehicles(_SERIES_OF)}) AS v "
        "  ON v.fund_series_id = h.fund_series_id AND v.holding_cusip = h.holding_cusip "
        f"WHERE h.fund_series_id IN ({_SERIES_OF}) "
        f"  AND h.asset_cat != 'STIV' AND {_NOT_COLLAPSED}"
    )
    return sql, {"symbol": symbol.upper()}


MARKET_SNAPSHOT_COLUMNS = (
    "symbol", "as_of", "price", "price_date", "price_source", "market_cap", "enterprise_value",
    "pe", "ps", "pfcf", "ev_ebitda", "ev_revenue", "price_to_book", "volatility_1y",
    "forward_revenue_growth", "forward_revenue_source", "split_factor",
    # The book lens (transform/book_lens.py, DDL 036).
    "tbvps_common", "rote", "rote_basis", "book_lens_cohort", "justified_ptb", "book_lens_resid_sd")


def market_snapshot(symbols: list[str]) -> tuple[str, dict]:
    """The newest day's snapshot rows for `symbols` (transform/market_snapshot.py)."""
    sql = (f"SELECT {', '.join(MARKET_SNAPSHOT_COLUMNS)} FROM market_snapshot FINAL "
           "WHERE symbol IN {s:Array(String)} "
           "AND as_of = (SELECT max(as_of) FROM market_snapshot)")
    return sql, {"s": [x.upper() for x in symbols]}


def fund_nav(symbol: str) -> tuple[str, dict]:
    """A fund's reported NAV per share, newest first, with the net assets it
    filed on that date where it filed an N-PORT then."""
    sql = (
        "SELECT n.as_of, n.nav_per_share, n.shares_outstanding, n.source, f.net_assets "
        "FROM fund_nav AS n FINAL "
        "LEFT JOIN (SELECT fund_series_id, period_end, net_assets FROM fund_filings FINAL) AS f "
        "  ON f.fund_series_id = n.fund_series_id AND f.period_end = n.as_of "
        f"WHERE n.fund_series_id IN ({_SERIES_OF}) "
        "ORDER BY n.as_of DESC, n.source = 'report' DESC"
    )
    return sql, {"symbol": symbol.upper()}


def latest_fund_navs(symbols: list[str]) -> tuple[str, dict]:
    """Each ticker's newest reported NAV per share as (ticker, as_of, nav), for
    many funds in one read: the market snapshot's fallback for a fund with no
    exchange price, which needs neither the net assets nor fund_filings."""
    sql = (
        "SELECT t.ticker, n.as_of, n.nav_per_share FROM fund_nav AS n FINAL "
        "INNER JOIN (SELECT ticker, series_id FROM fund_tickers "
        "            WHERE ticker IN {s:Array(String)}) AS t ON t.series_id = n.fund_series_id "
        "ORDER BY t.ticker, n.as_of DESC, n.source = 'report' DESC LIMIT 1 BY t.ticker"
    )
    return sql, {"s": [x.upper() for x in symbols]}


def fund_net_assets(symbol: str) -> tuple[str, dict]:
    """A fund's net assets at its newest N-PORT period."""
    sql = (
        "SELECT period_end, net_assets FROM fund_filings FINAL "
        f"WHERE fund_series_id IN ({_SERIES_OF}) AND net_assets IS NOT NULL "
        "ORDER BY period_end DESC LIMIT 1"
    )
    return sql, {"symbol": symbol.upper()}


def fund_cash(symbol: str) -> tuple[str, dict]:
    """Percent of a fund's net assets in money-market funds at its latest period."""
    sql = (
        f"WITH latest AS ({_latest_period(_SERIES_OF)}) "
        "SELECT sumIf(h.pct, h.asset_cat = 'STIV') "
        "FROM etf_holdings AS h FINAL "
        "INNER JOIN latest AS l "
        "  ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
        f"WHERE h.fund_series_id IN ({_SERIES_OF})"
    )
    return sql, {"symbol": symbol.upper()}


def etf_exposure(symbol: str, limit: int = 50) -> tuple[str, dict]:
    """Which funds hold a stock, largest position first.

    Each fund comes with where the stock ranks in it and what the fund is
    worth, because "4% of the fund" reads differently as its largest position
    than as its fortieth. The rank is counted the way `etf_holdings` lists a
    portfolio — cash and placeholder lines left out — so a fund page and this
    answer agree on it. Ties share a rank.
    """
    # `holding_ticker` is not in the sort key; the `by_ticker` projection
    # (DDL 055) finds the funds that hold the stock and `fund_latest` their
    # newest period. Every step after it is narrowed to those funds' key ranges. Unfiltered, `latest` aggregated
    # every fund and the rank re-read the whole table.
    held = "SELECT fund_series_id FROM etf_holdings WHERE holding_ticker = {symbol:String}"
    sql = (
        f"WITH latest AS ({_latest_period(held)}), "
        "target AS ("
        "    SELECT h.fund_series_id AS sid, h.period_end AS pe, any(h.fund_name) AS fund_name, "
        # Unmerged parts can hold the same line twice; max() reads it once.
        "           max(h.shares) AS shares, max(h.value) AS value, max(h.pct) AS pct "
        "    FROM etf_holdings AS h "
        "    INNER JOIN latest AS l "
        "      ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
        f"    WHERE h.fund_series_id IN ({held}) AND h.holding_ticker = {{symbol:String}} "
        "    GROUP BY sid, pe "
        "    ORDER BY value DESC LIMIT {lim:UInt32}) "
        "SELECT c.fund_ticker, t.fund_name, t.shares, t.value, t.pct, t.pe, "
        "       r.rank, r.holdings, a.net_assets "
        "FROM target AS t "
        "INNER JOIN ("
        f"    SELECT series_id, argMin(ticker, {_ETF_CLASS_RANK}) AS fund_ticker "
        "    FROM fund_tickers WHERE series_id IN (SELECT sid FROM target) "
        "    GROUP BY series_id) AS c ON c.series_id = t.sid "
        "LEFT JOIN ("
        "    SELECT h.fund_series_id AS sid, "
        "           uniqExactIf(h.holding_cusip, h.pct > p.pct) + 1 AS rank, "
        "           uniqExact(h.holding_cusip) AS holdings "
        "    FROM etf_holdings AS h "
        "    INNER JOIN target AS p ON p.sid = h.fund_series_id AND p.pe = h.period_end "
        f"    WHERE h.fund_series_id IN ({held}) AND h.asset_cat != 'STIV' AND {_NOT_COLLAPSED} "
        "    GROUP BY sid) AS r ON r.sid = t.sid "
        "LEFT JOIN ("
        "    SELECT fund_series_id, period_end, any(net_assets) AS net_assets "
        "    FROM fund_filings FINAL WHERE fund_series_id IN (SELECT sid FROM target) "
        "    GROUP BY fund_series_id, period_end) AS a "
        "  ON a.fund_series_id = t.sid AND a.period_end = t.pe "
        "ORDER BY t.value DESC"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit}


def fund_type(ticker: str) -> str:
    """`ETF` or `Fund` (a mutual-fund class), by the ticker-shape rule `symbols`
    uses: a US mutual-fund class is five characters ending in X. Six-letter
    variable-annuity accounts (TIAA's QCGRFX) are not exchange-traded either."""
    return "Fund" if re.fullmatch(r"[A-Z]{4,5}X", ticker or "") else "ETF"


def symbols(exchange: str | None = None, asset_types: list[str] | None = None,
            limit: int = 50000) -> tuple[str, dict]:
    """The tradable symbol master: operating companies plus fund share classes.

    Two lineages, because the SEC keeps them apart. Operating companies come from
    their own submissions (`company_profiles`, name/exchange/sector included);
    funds are not filers of that kind and come from the share-class ticker file,
    with the fund's name recovered from whatever N-PORT holdings we hold for it.

    `asset_type` distinguishes them. Within funds, an exchange-traded class is
    told from a mutual-fund class by ticker shape: a US mutual-fund class is
    conventionally five characters ending in X, and everything else listed is
    an ETF.

    That shape test is a heuristic and it misfires, so it is no longer the last
    word: a symbol whose company row carries an operating SIC is a Stock however
    the fund file labels it. SpaceX trades as SPCX, four letters ending in X,
    and shares that ticker with a fund share class — it was classified `Fund`
    and disappeared from search entirely. Trusts carry no SIC, so QQQ and SPY
    are still resolved by the fund lineage.
    """
    params: dict = {"lim": limit}
    having_parts: list[str] = []
    if asset_types:
        # A consumer that shows a symbol picker wants Stock and ETF; the 23,397
        # mutual-fund share classes are correct data and would bury them.
        having_parts.append("asset_type IN {types:Array(String)}")
        params["types"] = asset_types
    having = ""
    if exchange:
        # Applied after the merge: filtering the union would drop a company's
        # row and leave the blank-exchange fund row behind, mislabelling it.
        having_parts.append("exchange = {exchange:String}")
        params["exchange"] = exchange
    if having_parts:
        having = " HAVING " + " AND ".join(having_parts)
    sql = (
        "SELECT symbol, "
        # A symbol present in both lineages is one security, not two: Invesco's
        # QQQ trust is a registrant with submissions *and* a fund share class,
        # and a master listing it twice is simply wrong.
        #
        # The identifying row is the one with an operating SIC where there is
        # one, then any row with a non-empty value. `max(name)` took whichever
        # string sorted last, which named SpaceX "The SPAC and New Issue ETF"
        # after the fund share class it collides with.
        "       argMax(name, (has_operating_sic, name != '')) AS name, "
        # "" sorts below any real exchange, so a company's listing venue wins
        # over the blank a share class carries.
        "       argMax(exchange, (has_operating_sic, exchange != '')) AS exchange, "
        # 'ETF' < 'Fund' < 'Stock' alphabetically, which is the precedence we
        # want: appearing in the fund file settles what a symbol is.
        # An operating SIC settles it, ahead of the fund file.
        #
        # `min(asset_type)` alone let the fund lineage win every collision, and
        # tickers do collide: SpaceX (SPCX, SIC 7370, Nasdaq, files 10-Ks) shares
        # its ticker with a fund share class, was labelled `Fund` because it is
        # four letters ending in X, and then vanished from every `Stock,ETF`
        # listing — so it could not be found in search at all.
        #
        # A registrant that carries an operating SIC is a company whatever else
        # uses its ticker. Trusts do not: Invesco's QQQ and the SPDR S&P 500
        # trust both have an EMPTY sic, so the fund lineage still wins for them
        # and the case the original comment cared about is preserved.
        "       if(max(has_operating_sic), 'Stock', min(asset_type)) AS asset_type "
        "FROM ("
        "    SELECT symbol, name, exchange, 'Stock' AS asset_type, "
        "           sic != '' AS has_operating_sic "
        "    FROM company_profiles WHERE symbol != '' "
        "    UNION ALL "
        "    SELECT f.ticker AS symbol, "
        "           coalesce(any(h.series_name), '') AS name, "
        "           '' AS exchange, "
        # A US mutual-fund class ticker is FIVE characters ending in X. The
        # test used to be "four or fewer and not ending in X", which buried 331
        # genuine ETFs whose tickers happen to end in one — SPRX, ACWX, SOXX —
        # under the mutual-fund label, and a picker showing Stock and ETF never
        # saw them. Six letters ending in X are TIAA-CREF annuity accounts
        # (QCGRFX), not exchange-traded either. The same rule as the EOD
        # universe and `fund_type` (`^[A-Z]{4,5}X$`).
        "           if(match(f.ticker, '^[A-Z]{4,5}X$'), 'Fund', 'ETF') AS asset_type, "
        "           0 AS has_operating_sic "
        "    FROM fund_tickers AS f "
        # One name per series, not every holding row: joined whole, the
        # millions of N-PORT lines were matched to each share class to take one.
        # (Aliased away from the column, or ClickHouse reads the WHERE as the
        # aggregate.)
        "    LEFT JOIN (SELECT fund_series_id, any(fund_name) AS series_name FROM etf_holdings "
        "WHERE fund_name != '' GROUP BY fund_series_id) AS h ON h.fund_series_id = f.series_id "
        "    WHERE f.ticker != '' "
        "    GROUP BY f.ticker "
        ") "
        "GROUP BY symbol"
        f"{having} ORDER BY symbol LIMIT {{lim:UInt32}}"
    )
    return sql, params


def insider_transactions(symbol: str, limit: int = 100,
                         since: str | None = None) -> tuple[str, dict]:
    """A company's Section 16 transactions, most recent first.

    Open-market codes are not filtered here: a grant (A), an option exercise (M)
    and a tax withholding (F) are all real events an insider panel should show,
    and the derived metrics do their own filtering to P and S.
    """
    params: dict = {"symbol": symbol.upper(), "lim": limit}
    floor = ""
    if since:
        floor = " AND txn_date >= {since:Date}"
        params["since"] = since
    sql = ("SELECT txn_date, insider_name, insider_role, code, shares, price, "
           "       value, filed, ownership "
           "FROM insider_transactions FINAL WHERE symbol = {symbol:String}"
           f"{floor} ORDER BY txn_date DESC, value DESC LIMIT {{lim:UInt32}}")
    return sql, params


def insider_activity(symbol: str, months: int = 24,
                     since: str | None = None) -> tuple[str, dict]:
    """Open-market insider buying and selling, bucketed by month.

    The derived insider metrics (`net_insider_value`, `insider_buy_sell_ratio`)
    are single point-in-time scores — they answer "where do insiders stand
    now", not "what has the pattern been". This is the series behind them.

    Only P and S are counted. A grant, an option exercise and a tax withholding
    are real filings an insider table should list, but none of them is a
    decision to buy or sell at the market, and mixing them into a net figure
    turns routine compensation into apparent conviction. Forms 4 for a large
    company are dominated by exactly those codes.

    Buyers and sellers are counted `uniqExact` on the insider rather than on
    filings: one officer disposing through eight tranches in a day is one
    seller, and counting rows would read as a boardroom stampede. Breadth is
    the point of the count — a single insider selling more is a different fact
    from many insiders selling.

    Months with no open-market activity are absent rather than zero-filled; the
    caller places them on its own axis and can tell a quiet month from a month
    outside our coverage.
    """
    params: dict = {"symbol": symbol.upper(), "months": months}
    floor = ""
    if since:
        floor = " AND txn_date >= {since:Date}"
        params["since"] = since
    sql = ("SELECT toStartOfMonth(txn_date) AS month, "
           "       sumIf(value, code = 'P') AS bought_value, "
           "       sumIf(value, code = 'S') AS sold_value, "
           "       sumIf(shares, code = 'P') AS bought_shares, "
           "       sumIf(shares, code = 'S') AS sold_shares, "
           "       uniqExactIf(insider_name, code = 'P') AS buyers, "
           "       uniqExactIf(insider_name, code = 'S') AS sellers, "
           "       count() AS filings "
           "FROM insider_transactions FINAL "
           "WHERE symbol = {symbol:String} AND code IN ('P', 'S') "
           "  AND txn_date >= toStartOfMonth("
           "        subtractMonths(today(), {months:UInt16}))"
           f"{floor} "
           "GROUP BY month ORDER BY month")
    return sql, params


def option_positions(symbol: str, put_call: str | None = None,
                     limit: int = 25) -> tuple[str, dict]:
    """Disclosed 13F option positions in one issuer, latest settled quarter.

    **This is not a list of short sellers, and must not be presented as one.**
    It is the nearest thing US filings offer — 13F covers long positions only
    and Form SHO keeps manager-level shorts confidential until 2028 — but the
    top of any large-cap put list is market makers and options dealers, whose
    puts are inventory from making markets rather than a view on the company.
    NVDA's largest put holders are Jane Street, Susquehanna and Citadel.

    Ordered by `value`, not `shares`. Filers disagree about the units of the
    share column on option lines: 376 of 387 managers reporting NVDA puts state
    underlying shares (a median of $174 per share, which is the price), and
    eleven state something else entirely. The dollar value is the filer's own
    figure and is consistent; the share count is not, so it is returned for
    display but never ranked on.

    "Latest quarter" uses the same settled-quarter rule as `holders`: filings
    arrive over 45+ days, so the newest quarter present is a thin slice of
    early filers and reporting it would show a handful of small managers as the
    largest option holders.
    """
    params: dict = {"symbol": symbol.upper(), "lim": limit}
    side = ""
    if put_call:
        side = " AND put_call = {side:String}"
        params["side"] = put_call.title()
    sql = (
        "WITH q AS ("
        "    SELECT period_end, count(DISTINCT holder_cik) AS filers "
        "    FROM institutional_option_positions WHERE symbol = {symbol:String} "
        "    GROUP BY period_end ORDER BY period_end DESC LIMIT 8"
        "), reported AS ("
        "    SELECT max(period_end) FROM q "
        "    WHERE filers >= (SELECT max(filers) FROM q) / 2"
        ") "
        # Aliased `quarter_end`, not `period_end`: an aggregate sharing a name
        # with a column the WHERE clause filters on is rejected outright
        # (ILLEGAL_AGGREGATION), the same shadowing that broke `min(filed) AS
        # filed` in the earnings query.
        "SELECT argMax(holder_name, filed) AS holder_name, holder_cik, put_call, "
        "       argMax(shares, filed) AS shares, argMax(value, filed) AS value, "
        "       max(period_end) AS quarter_end "
        "FROM institutional_option_positions "
        "WHERE symbol = {symbol:String} "
        "AND period_end = (SELECT * FROM reported)"
        f"{side} "
        "GROUP BY holder_cik, put_call "
        "ORDER BY value DESC LIMIT {lim:UInt32}"
    )
    return sql, params


def fails_to_deliver(symbol: str, limit: int = 500,
                     since: str | None = None) -> tuple[str, dict]:
    """Settlement failures and the SEC's own closing price, newest first.

    Two things from one file, and they answer different questions.

    `price` is published by the SEC, so unlike every other price on this
    platform it is public domain and may be redistributed. It is a usable mark
    for anything struck at a point in time.

    **It is the close of the day BEFORE the settlement date.** Against
    `eod_bars`, joining on the settlement date gives a median difference of
    0.78% and 40% agreement within half a percent; shifted back one day the
    median difference is exactly 0. A caller aligning this with a trade-dated
    series must shift it.

    The shift is one day and does not track the settlement cycle. US equities
    moved from T+2 to T+1 in May 2024, and the one-day shift is exact on both
    sides of that change — over 2023 Q1 it still gives a median difference of 0
    where a two-day shift gives 1.19%.

    `quantity` is shares that failed to deliver in NSCC's CNS system. It is
    short-adjacent and, unlike FINRA short interest, resellable — but it is not
    short interest and must not be served as it. A fail is a delivery that did
    not happen, not a position anyone holds.

    **Coverage is a side effect of trading, not a register.** A security with
    no fails on a date is absent, so the series is dense for liquid names and
    sparse otherwise: across August 2026, MSFT appeared on all 21 settlement
    days, AAPL on 15 and P on 5. Gaps are returned as gaps rather than filled,
    because a day with no fails and a day outside coverage are the same
    absence here and neither is a zero.
    """
    params: dict = {"symbol": symbol.upper(), "lim": limit}
    floor = ""
    if since:
        floor = " AND settlement_date >= {since:Date}"
        params["since"] = since
    sql = ("SELECT settlement_date, "
           "       argMax(quantity, ingested_at) AS quantity, "
           "       argMax(price, ingested_at) AS price "
           "FROM fails_to_deliver "
           "WHERE symbol = {symbol:String}"
           f"{floor} "
           "GROUP BY settlement_date "
           "ORDER BY settlement_date DESC LIMIT {lim:UInt32}")
    return sql, params


#: Every symbol's latest market cap, from a snapshot (DDL 053) rather than an
#: aggregate over every market cap ever computed, on each call (DATA-P-05).
#: Common stock only (`security_lines`). A preferred's stored cap was its
#: issuer's common share count at the preferred's price, and the per-issuer
#: dedupe keeps the largest: Soluna's preferred SLNHP ($2.69bn) stood in for
#: its common SLNH ($134M) in WULF's, IREN's and CoreWeave's peer lists.
#: And priced lately: an acquired or delisted company keeps its last market cap
#: for good, and ranked as a peer at it. Some companies are priced only at 13F
#: quarter ends, so the limit is the longest such a price stands in use: a
#: quarter (92 days), the 45 days filers have after the next one, and a week
#: for the Sunday job that reads them, 144 days, with a holiday's slack. The
#: subject is kept at any age: it is measured by its last known size.
PEER_CAP_DAYS = 150


def _caps(non_common: str) -> str:
    return (f"caps AS (SELECT symbol, mcap FROM snap_market_cap WHERE symbol NOT IN ({non_common}) "
            f"AND (last_dt >= today() - {PEER_CAP_DAYS} OR symbol = {{symbol:String}}))")


#: The code peers are ranked by (sic_overrides.peer_code), over a profile row.
_PEER_CODE = sic_overrides.peer_code_sql("cik", "sic")
_P_PEER_CODE = sic_overrides.peer_code_sql("p.cik", "p.sic")


def peer_identity(symbol: str) -> tuple[str, dict]:
    """The subject's own SIC, industry, sector and CIK — to label peers correctly."""
    return ("SELECT sic, industry, sector, cik FROM company_profiles "
            "WHERE symbol = {symbol:String} LIMIT 1"), {"symbol": symbol.upper()}


#: Half-width of the comparable-size band, in natural logs. ln(10) ~ 2.303, so
#: a peer within ten times the subject's market cap either way counts as the
#: same scale.
_SIZE_BAND_LOG = 2.303

#: How the SEC fails file describes an exchange-traded note or a listed debt
#: security: UBS "ETRACS", Barclays "iPath", "ETN", "NOTE DUE". Word-bounded,
#: so UiPath is not an iPath note.
_NOTE_PATTERN = r"(ETRACS|\\bETNS?\\b|\\bIPATH\\b|EXCHANGE TRADED N|\\bNOTES?\\b)"

#: Beyond this — a hundred times either way — a shared industry code stops
#: making two companies comparable. Apple's exact code, 3571, holds One Stop
#: Systems, Zepp and Socket Mobile at a few hundred million dollars; JPMorgan's
#: 6021 holds community banks. They outranked every same-sector company of
#: Apple's or JPMorgan's scale, because industry beat sector absolutely.
_FAR_SIZE_LOG = 4.605


class LeftOut(NamedTuple):
    """The symbols the peer queries leave out, each as what goes inside
    IN (...): a subquery (`LEFT_OUT`), or the literals `peer_lists` keeps."""
    non_common: str
    notes: str
    misfits: str


_MISFITS = ("SELECT DISTINCT symbol FROM business_peers WHERE code_misfit = 1 "
            "AND computed_at = (SELECT max(computed_at) FROM business_peers)")

#: Worked out inside the query itself. The notes are read for one company's
#: candidates only (symbol leads the table's key): two years of every symbol's
#: fails, a regex per row, for one company.
LEFT_OUT = LeftOut(
    security_lines.NON_COMMON_SQL,
    "SELECT DISTINCT symbol FROM fails_to_deliver "
    "      WHERE symbol IN (SELECT symbol FROM company_profiles "
    "                       WHERE sector = (SELECT sector FROM me) "
    f"                          OR substring({_PEER_CODE}, 1, 3) = substring((SELECT sic FROM me), 1, 3)) "
    "        AND settlement_date >= today() - 730 "
    f"        AND match(upper(description), '{_NOTE_PATTERN}')",
    _MISFITS)

#: The same three for every company at once, as `peer_lists` reads them. Only
#: symbols with a market cap: the others are in no peer list, and the short
#: lists keep the query text small.
_CAPPED = "symbol IN (SELECT symbol FROM snap_market_cap)"
LEFT_OUT_READS = LeftOut(
    f"SELECT symbol FROM snap_market_cap WHERE symbol IN ({security_lines.NON_COMMON_SQL})",
    f"SELECT DISTINCT symbol FROM fails_to_deliver WHERE {_CAPPED} "
    "AND settlement_date >= today() - 730 "
    f"AND match(upper(description), '{_NOTE_PATTERN}')",
    f"{_MISFITS} AND {_CAPPED}")


def peers(symbol: str, limit: int = 10, left_out: LeftOut = LEFT_OUT) -> tuple[str, dict]:
    """Comparable companies: same SIC industry, nearest in size.

    The two things that make a company comparable are what it does and how big
    it is. SIC comes from the filer's own submissions, and size from market cap —
    both already ours, both explainable, where a vendor's peer list is an
    assertion and an LLM's is a guess that costs money per symbol.

    Three tiers: the exact SIC code, then SIC's three-digit industry GROUP,
    then the sector as a last filler. The middle tier exists because a
    four-digit code is finer than an industry — Lumentum is alone in 3669 at
    its size while Ciena and Fabrinet sit in 3661 — and without it the sector
    filler matched on size across all of Technology and returned a video-game
    publisher.

    Same-industry matches come first and sector matches only fill the remainder.
    Scoring the two together reads as more sophisticated and is worse: with a
    single score, Coca-Cola's peers picked up Procter & Gamble, GE Vernova and
    Merck ahead of Keurig Dr Pepper, because a $300bn company in the same broad
    sector scored better than a $45bn one in the same actual industry.

    Within each tier, closeness is measured on the *log* of market cap, so a
    $10bn company is as near a $30bn one as $1bn is to $3bn. On a linear scale
    every megacap's peer list would be the other megacaps and nothing else would
    rank at all.

    Gross margin is the third tier, between industry and size. Two companies can
    share a SIC code and sell a completely different dollar of revenue: T1 Energy
    earns 19.6% gross margin, and its SIC neighbours included one name at 85% and
    another whose margin is stored as 2996%. Ranking those alongside actual solar
    manufacturers put an 11x sales multiple on a company the market prices at
    2.1x. Margin is a TIER, not a filter — an off-band peer still ranks, just
    below the comparable ones, so a thin industry keeps a usable list.

    Peers are deduplicated by CIK, and the subject's own CIK is excluded. A
    filer registers every share class, warrant and unit under one CIK, so
    without this Alphabet is its own peer and Core Scientific fills three slots.

    The honest limitation: SIC is granular, so a thin code gives a thin list.
    Apple files under 3571 (Electronic Computers) alongside a handful of small
    firms, and the sector filler is what makes its list usable. That is a
    property of the classification, not a defect in the query — and unlike a
    bought list, anyone holding the same filings can reproduce it.
    """
    # Percent, as metric_values stores it. The upper bound rejects a stored
    # margin that cannot be real rather than ranking on it.
    gm_band = ("(SELECT gm FROM my_gm) > 0 AND g.gm > 1 AND g.gm < 95 "
               "AND g.gm >= (SELECT gm FROM my_gm) * 0.4 "
               "AND g.gm <= (SELECT gm FROM my_gm) * 2.5")
    sql = (
        # `sic` here is the code peers are ranked by (sic_overrides.peer_code):
        # a listed miner's is its category, so its same-code peers are the
        # other miners rather than the lenders that share its filed 6199.
        "WITH me AS ("
        f"    SELECT {_PEER_CODE} AS sic, sector, cik FROM company_profiles "
        "    WHERE symbol = {symbol:String} LIMIT 1"
        # Every company's latest market cap, and its gross margin (the median
        # of its last four quarters, DDL 054), are snapshots recomputed every
        # 15 minutes, not aggregated over every company's history per call.
        "), " + _caps(left_out.non_common) + ", "
        "my_cap AS (SELECT mcap FROM caps WHERE symbol = {symbol:String}"
        "), gms AS (SELECT symbol, gm FROM snap_gross_margin"
        "), my_gm AS (SELECT gm FROM gms WHERE symbol = {symbol:String}) "
        # One row per ISSUER, not per ticker.
        #
        # A CIK lists every security it has registered, so the raw join returns
        # Alphabet as its own peer (GOOG beside GOOGL), Core Scientific three
        # times (CORZ, CORZZ, CORZW) and Microchip beside its own preferred
        # (MCHP, MCHPP). None of those is a comparable company — they are the
        # same company's other share classes, warrants and units, and they
        # crowded out the real peers inside the LIMIT.
        #
        # Deduplicating on CIK fixes both halves at once: `cik != me.cik` drops
        # the subject's own siblings, and picking one ticker per CIK stops a
        # single issuer occupying several slots. The survivor is the highest
        # market cap, which is the common stock — a warrant or a thin second
        # class never carries the larger capitalisation.
        "SELECT symbol, name, sic, industry, sector, mcap, cik FROM ("
        "  SELECT p.symbol AS symbol, p.name AS name, p.sic AS sic, "
        "         p.industry AS industry, p.sector AS sector, c.mcap AS mcap, "
        "         p.cik AS cik, "
        f"         {_P_PEER_CODE} AS pc, "
        "         row_number() OVER (PARTITION BY p.cik ORDER BY c.mcap DESC, "
        "                            length(p.symbol) ASC) AS rn, "
        f"         if({gm_band}, 0, 1) AS gm_tier, "
        # Three tiers, not two, because SIC's four-digit code is finer than an
        # industry. Lumentum sits alone in 3669 above $9bn — its real
        # comparables are Ciena and Fabrinet in 3661 and Coherent in 3827 — so
        # the exact-code tier was exhausted by seven sub-$10bn names and the
        # sector filler reached across the whole of Technology on size alone,
        # returning Electronic Arts, a video-game publisher, as a peer of an
        # optical-components maker.
        #
        # The middle tier is SIC's own three-digit industry GROUP, so this
        # borrows the classification's existing hierarchy rather than inventing
        # a similarity measure. It pulls Lumentum's cohort from 8 to 31.
        "         multiIf(pc != '' AND pc = (SELECT sic FROM me), 0, "
        "                 pc != '' AND substring(pc, 1, 3) "
        "                   = substring((SELECT sic FROM me), 1, 3), 1, "
        "                 2) AS sic_code_tier, "
        # Within an order of magnitude on market cap. Turtle Beach shares
        # Lumentum's exact SIC code at 0.3% of its size, and a $0.2bn company
        # does not price like a $67bn one whatever the code says.
        f"         multiIf(abs(log(c.mcap) - log((SELECT mcap FROM my_cap))) "
        f"            <= {_SIZE_BAND_LOG}, 0, "
        f"            abs(log(c.mcap) - log((SELECT mcap FROM my_cap))) "
        f"            <= {_FAR_SIZE_LOG}, 1, 2) AS size_tier, "
        # Inside a real industry match, being the right SIZE beats being the
        # exact code, so a same-group company of comparable scale (Ciena)
        # outranks a same-code microcap (Turtle Beach). Industry beats sector
        # down to a hundredfold size gap; past that, a same-sector company of
        # comparable scale ranks first, and the industry match is a filler.
        "         multiIf(sic_code_tier <= 1 AND size_tier <= 1, size_tier * 2 + sic_code_tier, "
        "                 sic_code_tier > 1 AND size_tier = 0, 4, "
        "                 sic_code_tier <= 1, 5 + sic_code_tier, "
        "                 6 + size_tier) AS sic_tier "
        "  FROM company_profiles AS p "
        "  INNER JOIN caps AS c ON c.symbol = p.symbol "
        "  LEFT JOIN gms AS g ON g.symbol = p.symbol "
        "  WHERE p.symbol != {symbol:String} "
        # Not a note. A bank registers its exchange-traded notes under its own
        # CIK, so UBS AG's ETRACS notes carry the bank's SIC code and market
        # value and ranked as JPMorgan peers (UCIB). The symbol master has no
        # security type, but the SEC fails file describes each security.
        f"    AND p.symbol NOT IN ({left_out.notes}) "
        "    AND c.mcap > 0 "
        "    AND (p.cik = 0 OR p.cik != (SELECT cik FROM me)) "
        # Not a peer by registration code alone when its filed description
        # says it is in another business: SpaceX (7370, as software) is no
        # peer of Microsoft's. It still ranks wherever its business matches.
        f"    AND p.symbol NOT IN ({left_out.misfits}) "
        "    AND ((pc != '' AND pc = (SELECT sic FROM me)) "
        "         OR (pc != '' AND substring(pc, 1, 3) "
        "             = substring((SELECT sic FROM me), 1, 3)) "
        "         OR p.sector = (SELECT sector FROM me)) "
        ") WHERE rn = 1 "
        "ORDER BY sic_tier, gm_tier, "
        "  abs(log(mcap) - log((SELECT mcap FROM my_cap))) "
        "LIMIT {lim:UInt32}"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit}


#: Words that may sit beside "CEO" in a *corporate* chief executive's title.
#: Anything else after the token names a business unit — "CEO Microsoft
#: Commercial", "CEO Worldwide Amazon Stores" — and belongs to a divisional
#: chief executive who also files Form 4s. Taking the most recent CEO-ish filer
#: returns Judson Althoff for Microsoft and Douglas Herrington for Amazon rather
#: than Satya Nadella and Andy Jassy.
_CEO_RANK_WORDS = ("chairman|chair|president|founder|co|director|interim|acting"
                   "|executive|officer|principal|vice|board|and|the|of")


def company_ceo(symbol: str) -> tuple[str, dict]:
    """The chief executive, derived from Section 16 filings.

    An officer's title is a structured field on every Form 4, so the CEO can be
    read off filings the platform already holds — no vendor, no NLP, and it
    updates itself the next time the person files.

    Corporate titles are told from divisional ones by what is left after the
    "CEO" token is removed: a rank word ("Chairman and CEO") or nothing at all,
    versus a business unit. Ties break on the most recently filed title, so a
    succession follows the filings.
    """
    sql = (
        # NB: alias the aggregates away from the column names they read.
        # `argMax(insider_role, filed) AS insider_role` makes ClickHouse push the
        # outer WHERE into the aggregate and fail with ILLEGAL_AGGREGATION.
        "SELECT insider_name, role FROM ("
        "  SELECT insider_name, argMax(insider_role, filed) AS role, "
        "         max(filed) AS last_filed, "
        "         min(if(match("
        "               replaceRegexpAll("
        "                 replaceRegexpAll(lower(insider_role), "
        "                   'chief executive officer|\\\\bceo\\\\b', ' '), "
        "                 '[^a-z]+', ' '), "
        f"               '^ *(({_CEO_RANK_WORDS}) *)*$'), 0, 1)) AS divisional "
        "  FROM insider_transactions "
        "  WHERE symbol = {symbol:String} "
        "    AND (positionCaseInsensitive(insider_role, 'chief executive') > 0 "
        "         OR match(insider_role, '(?i)\\\\bCEO\\\\b')) "
        "  GROUP BY insider_name"
        ") ORDER BY divisional, last_filed DESC LIMIT 1"
    )
    return sql, {"symbol": symbol.upper()}


def customer_text(symbol: str) -> tuple[str, dict]:
    """What the latest 10-K says of customers and competitors."""
    return ("SELECT customer_text, accession, filed FROM company_narrative FINAL "
            "WHERE symbol = {symbol:String} ORDER BY filed DESC LIMIT 1"), {"symbol": symbol.upper()}


def officer_filers(symbol: str) -> tuple[str, dict]:
    """Each insider's filings by title, with a year's open-market trades. Two
    owners on one Form 4 file the same trade, so a filing's line counts once."""
    return ("SELECT insider_name, insider_role, min(filed), max(filed), "
            "sumIf(value, code = 'S' AND txn_date >= today() - 365), "
            "sumIf(value, code = 'P' AND txn_date >= today() - 365) "
            "FROM insider_transactions FINAL WHERE symbol = {symbol:String} "
            "GROUP BY insider_name, insider_role"), {"symbol": symbol.upper()}


def officer_photos(symbol: str) -> tuple[str, dict]:
    return ("SELECT person, url, page, credit, license FROM officer_photos FINAL WHERE cik IN "
            "(SELECT cik FROM company_profiles WHERE symbol = {symbol:String} AND cik > 0)"), {"symbol": symbol.upper()}


def leadership_filings(symbol: str, limit: int = 6) -> tuple[str, dict]:
    """8-Ks of the past year on directors and officers, newest first, with the
    summary written for each, if any."""
    return ("SELECT e.day, e.accession, e.url, n.id, n.summary FROM ("
            "  SELECT max(filed) AS day, accession, any(url) AS url FROM eightk_events "
            "  WHERE symbol = {symbol:String} AND filed >= today() - 365 "
            "  AND items LIKE '%Departure of Directors%' GROUP BY accession) AS e "
            "LEFT JOIN (SELECT id, summary, JSONExtractString(meta, 'accession') AS accession FROM news_items FINAL "
            "  WHERE source = 'sec' AND has(symbols, {symbol:String})) AS n ON n.accession = e.accession "
            "ORDER BY e.day DESC LIMIT {lim:UInt32}"), {"symbol": symbol.upper(), "lim": limit}


def newest_filing(symbol: str, after: str) -> tuple[str, dict]:
    """The newest report or 8-K filed after a day: (form, filed, url)."""
    return ("SELECT form, toString(day), url FROM ("
            "  SELECT '8-K' AS form, max(filed) AS day, argMax(url, filed) AS url FROM eightk_events "
            "  WHERE symbol = {symbol:String} AND filed > {after:Date} "
            "  UNION ALL "
            "  SELECT if(argMax(period_type, (filed, period_type = 'annual')) = 'annual', 'annual report', 'quarterly report'), "
            "  max(filed), '' FROM financials_std "
            "  WHERE symbol = {symbol:String} AND filed > {after:Date} AND NOT startsWith(tag, '8-K:')) "
            # An empty side reads 1970; a report outranks the 8-K of its day.
            "WHERE day > {after:Date} ORDER BY day DESC, form = '8-K' LIMIT 1"), {"symbol": symbol.upper(), "after": after}


def cash_flows(symbol: str) -> tuple[str, dict]:
    return ("SELECT period_type, period_end, field, argMax(value, filed) FROM financials_std FINAL "
            "WHERE symbol = {symbol:String} AND statement = 'cashflow' AND period_end >= today() - 900 "
            "AND field IN ('operating_cash_flow', 'capex', 'buybacks', 'dividends_paid') "
            "AND period_type IN ('quarterly', 'annual') GROUP BY period_type, period_end, field"), {"symbol": symbol.upper()}


def moat_text(symbol: str) -> tuple[str, dict]:
    """What the latest 10-K says keeps rivals out, and what could let them in."""
    return ("SELECT moat_text, accession, filed FROM company_narrative FINAL "
            "WHERE symbol = {symbol:String} ORDER BY filed DESC LIMIT 1"), {"symbol": symbol.upper()}


def company_narrative(symbol: str) -> tuple[str, dict]:
    """Business description, headcount and turnover extracted from the latest 10-K."""
    return ("SELECT description, employees, accession, filed, turnover "
            "FROM company_narrative FINAL WHERE symbol = {symbol:String} "
            "ORDER BY filed DESC LIMIT 1"), {"symbol": symbol.upper()}


def earnings(symbol: str, since: str | None = None, limit: int = 24) -> tuple[str, dict]:
    """Per-quarter earnings as filed, newest first, with the date each was filed.

    The EPS a company reported and the day that report reached the public, from
    the filing itself. Vendors serve an *adjusted* EPS beside their consensus —
    a different, un-auditable figure — so a dashboard that wants to show what
    the company actually reported has to read the filing, which is this.

    `argMax(value, filed)` for the value and `min(first_filed)` for the date answer
    two different questions about the same quarter: the newest restatement is
    the figure that stands, while the ORIGINAL filing is when the quarter became
    public. Taking `max(filed)` for both would re-date a two-year-old quarter to
    whenever a later filing repeated it as a comparative.
    """
    params = {"symbol": symbol.upper(), "lim": limit}
    floor = ""
    if since:
        floor = " AND period_end >= {since:Date}"
        params["since"] = since
    # Every quarter on today's share basis.
    #
    # A split does not change what a company earned, only the number of shares
    # it reports over. ServiceNow filed $2.40 for its September 2025 quarter on
    # 209m shares and, after a 5-for-1 split, reports $0.29 on 1,034m: charted
    # together they draw a collapse that never happened. Filings restate their
    # own comparatives, so the series heals a year later; until then the ratio
    # is what puts it right, and it is filed too (see ingest/splits.py).
    #
    # `filed < dt` and not `period_end < dt`: what matters is whether the figure
    # was struck before the split, not which period it covers. A pre-split
    # quarter restated afterwards is already on the new basis and must not be
    # divided again.
    # Carried as an array and multiplied per row, because a scalar subquery
    # cannot see the outer row's filing date in ClickHouse. The list is a
    # handful of dates at most.
    #
    # `if(empty(...))` and not arrayProduct alone: arrayProduct of an EMPTY
    # array returns 0, not 1. Dividing by it turned every quarter of every
    # company that never split into null — the many silently broken so the few
    # could be corrected.
    splits_cte = (
        "WITH (SELECT groupArray((dt, amount)) FROM corporate_actions FINAL "
        "      WHERE symbol = {symbol:String} AND kind = 'split' AND amount > 0 "
        "      AND dt <= today()) AS splits "
    )
    #
    # Each per-share figure by its OWN latest filing: a quarter's revenue is
    # repeated for years after its EPS last was, and dating the EPS by it left
    # Broadcom's two oldest 2023 quarters at $8.80 and $8.15 beside $0.77.
    def split_since(filed: str) -> str:
        applicable = f"arrayMap(x -> x.2, arrayFilter(x -> x.1 > f.{filed}, splits))"
        return f"if(empty({applicable}), 1, arrayProduct({applicable}))"
    sql = (
        # toNullable, because argMaxIf over no matching rows returns 0 for a
        # plain Float64 — and a quarter that reported no EPS would then serve
        # an EPS of exactly zero, which is a number the filing does not contain.
        "SELECT period_end,"
        "       argMaxIf(toNullable(value), filed, field = 'eps_diluted') AS eps_diluted,"
        "       argMaxIf(toNullable(value), filed, field = 'eps_basic') AS eps_basic,"
        "       argMaxIf(toNullable(value), filed, field = 'net_income') AS net_income,"
        "       argMaxIf(toNullable(value), filed, field = 'revenue') AS revenue,"
        # Aliased away from `filed`: naming it `filed` makes ClickHouse resolve
        # the argMaxIf order-by column to this aggregate and refuse the query.
        # The ORIGINAL filing from `first_filed`: a rebuild keeps one row per
        # figure, stamped with its latest filing, so `min(filed)` had become
        # the comparative a year later — NetApp's July 2025 quarter dated to
        # September 2026. The latest filing is still what the split factor
        # needs, since the value served is the one struck in it.
        "       min(first_filed) AS released,"
        "       maxIf(filed, field = 'eps_diluted') AS diluted_filed,"
        "       maxIf(filed, field = 'eps_basic') AS basic_filed "
        "FROM financials_std FINAL "
        "WHERE symbol = {symbol:String} AND period_type = 'quarterly' "
        "  AND field IN ('eps_diluted', 'eps_basic', 'net_income', 'revenue')"
        f"{floor} "
        "GROUP BY period_end "
        "HAVING isNotNull(eps_diluted) OR isNotNull(eps_basic) OR isNotNull(net_income) "
        "ORDER BY period_end DESC LIMIT {lim:UInt32}"
    )
    # Wrapped rather than joined: the factor depends on each row's own filing
    # date, and the per-share figures are the only ones a split touches —
    # net income and revenue are unaffected by it.
    sql = (
        splits_cte +
        "SELECT period_end,"
        f"       {_plausible_eps('f.eps_diluted / ' + split_since('diluted_filed'))} AS eps_diluted,"
        f"       {_plausible_eps('f.eps_basic / ' + split_since('basic_filed'))} AS eps_basic,"
        "       net_income, revenue, released,"
        f"       {split_since('diluted_filed')} AS split_factor "
        f"FROM ({sql}) AS f "
        "ORDER BY period_end DESC"
    )
    return _own_class(sql, [symbol]), params


def eps_guidance(symbol: str, limit: int = 60) -> tuple[str, dict]:
    """EPS guidance a company published, newest first.

    Ranges as filed; the caller takes the midpoint and matches each release to
    the quarter it guides. GAAP first where a company gave both, because the
    actual it will be set against is the filed figure.
    """
    return (
        "SELECT filed, scope, basis, eps_low, eps_high, evidence "
        "FROM eps_guidance FINAL WHERE symbol = {symbol:String} "
        "ORDER BY filed DESC, basis = 'gaap' DESC LIMIT {lim:UInt32}"
    ), {"symbol": symbol.upper(), "lim": limit}


def company_guidance(symbol: str, limit: int = 400) -> tuple[str, dict]:
    """Every revenue / EBITDA / FCF figure a company guided, newest filing first."""
    return (
        "SELECT metric, basis, scope, fiscal_year, fiscal_quarter, period_end, unit, low, high, "
        "prior_low, prior_high, filed, accession, url, evidence "
        "FROM company_guidance FINAL WHERE symbol = {symbol:String} "
        "ORDER BY filed DESC, metric, period_end LIMIT {lim:UInt32}"
    ), {"symbol": symbol.upper(), "lim": limit}


def growth_annual(symbol: str) -> tuple[str, dict]:
    """A company's filed annual revenue and acquisitions spend, last five years."""
    return (
        "SELECT field, period_end, argMax(value, filed), any(cik) FROM financials_std FINAL "
        "WHERE symbol = {symbol:String} AND period_type = 'annual' "
        "AND field IN ('revenue', 'acquisitions') AND period_end >= today() - 1900 "
        "GROUP BY field, period_end ORDER BY period_end"
    ), {"symbol": symbol.upper()}


def proforma_revenue(cik: int) -> tuple[str, dict]:
    """A company's pro forma revenue pairs, newest year and filing first."""
    return (
        "SELECT accession, filed, fy_end, pf_current, pf_prior FROM proforma_revenue FINAL "
        "WHERE cik = {cik:UInt64} ORDER BY fy_end DESC, filed DESC LIMIT 10"
    ), {"cik": int(cik)}


def organic_growth_stated(symbol: str) -> tuple[str, dict]:
    """The organic growth figures a company stated, newest release first."""
    return (
        "SELECT accession, filed, period_end, period_type, value_pct, words, url "
        "FROM organic_growth_stated FINAL WHERE symbol = {symbol:String} "
        "ORDER BY filed DESC, period_end DESC LIMIT 10"
    ), {"symbol": symbol.upper()}


def dilution_filings(symbol: str, since: str) -> tuple[str, dict]:
    """A company's 8-Ks that sell, or set up the sale of, dilutive securities,
    as classified (eightk_classifications); matched by CIK so a filing listed
    under a preferred or warrant ticker still reaches the common stock."""
    return ("SELECT filed, securities_kind, securities_confidence, headline, cik, accession "
            "FROM eightk_classifications FINAL "
            "WHERE cik IN (SELECT DISTINCT cik FROM eightk_events WHERE symbol = {symbol:String}) "
            "AND filed >= {since:Date} AND securities_kind IN {kinds:Array(String)} "
            "AND issues_securities >= 0.5 AND event_type != 'spac' ORDER BY filed"), \
        {"symbol": symbol.upper(), "since": since,
         "kinds": ["common_stock", "at_the_market", "convertible", "warrants"]}


def corporate_deals(symbol: str, limit: int = 100) -> tuple[str, dict]:
    """A company's deal 8-Ks, newest first."""
    return (
        "SELECT accession, filed, item, status, role, counterparty, agreement, consideration, "
        "consideration_basis, cash, contingent, shares_issued, per_share, form, evidence, url "
        "FROM corporate_deals FINAL WHERE symbol = {symbol:String} "
        "ORDER BY filed DESC LIMIT {lim:UInt32}"
    ), {"symbol": symbol.upper(), "lim": limit}


def latest_balance_sheet(symbol: str) -> tuple[str, dict]:
    """The latest filed balance sheet: its period end and the day it was filed."""
    return (
        "SELECT period_end, min(first_filed) FROM financials_std FINAL "
        "WHERE symbol = {symbol:String} AND field IN ('total_assets', 'stockholders_equity') "
        "GROUP BY period_end ORDER BY period_end DESC LIMIT 1"
    ), {"symbol": symbol.upper()}


def revenue_actuals(symbol: str) -> tuple[str, dict]:
    """Filed revenue by period, quarters and years, for guidance to be read against."""
    return (
        "SELECT period_type, period_end, argMax(value, first_filed) FROM financials_std FINAL "
        "WHERE symbol = {symbol:String} AND field = 'revenue' AND value > 0 "
        "AND period_type IN ('quarterly', 'annual') GROUP BY period_type, period_end"
    ), {"symbol": symbol.upper()}


def eps_reported(symbol: str, limit: int = 80) -> tuple[str, dict]:
    """EPS as the company reported it, both bases, newest release first."""
    return (
        "SELECT filed, basis, eps, accession FROM eps_reported FINAL "
        "WHERE symbol = {symbol:String} ORDER BY filed DESC LIMIT {lim:UInt32}"
    ), {"symbol": symbol.upper(), "lim": limit}


def listed_classes(symbol: str) -> tuple[str, dict]:
    """Whether the issuer's cover lists several classes of common (class_shares)."""
    return ("SELECT count() FROM class_shares WHERE symbol = {symbol:String}",
            {"symbol": symbol.upper()})


def adr_ratio(symbol: str) -> tuple[str, dict]:
    """Ordinary shares per traded share, read from the latest 20-F / 40-F."""
    return ("SELECT ratio, basis, accession FROM adr_ratios FINAL "
            "WHERE symbol = {symbol:String} LIMIT 1"), {"symbol": symbol.upper()}


def minority_class(symbol: str) -> tuple[str, dict]:
    """Whether the listed class is under 90% of the company's shares (an Up-C's
    Class A beside its Class V), from the latest cover: the symbol's own
    class_shares row, or its issuer's for another of its listings (warrants)."""
    return ("SELECT count() > 0 FROM (\n"
            "  SELECT argMax(shares, as_of) < 0.9 * argMax(total_shares, as_of) AS m\n"
            "  FROM class_shares FINAL WHERE symbol = {symbol:String}\n"
            "     OR (cik > 0 AND cik IN (SELECT cik FROM company_profiles FINAL\n"
            "                             WHERE symbol = {symbol:String}))\n"
            "  GROUP BY symbol) WHERE m"), {"symbol": symbol.upper()}


def up_c(symbol: str) -> tuple[str, dict]:
    """Whether the company is an Up-C, whose market value counts the partners'
    units and whose filed net income and equity are Class A's part
    (executors.UP_C_SQL)."""
    from metrics.engine.executors import UP_C_SQL

    return (f"SELECT count() > 0 FROM ({UP_C_SQL}) WHERE symbol = {{symbol:String}}",
            {"symbol": symbol.upper()})


def events(symbol: str, limit: int = 25) -> tuple[str, dict]:
    """A company's 8-K material events, most recent first."""
    return ("SELECT filed, period, accepted_at, items, url, accession "
            "FROM eightk_events FINAL WHERE symbol = {symbol:String} "
            "ORDER BY filed DESC, accepted_at DESC LIMIT {lim:UInt32}"), \
           {"symbol": symbol.upper(), "lim": limit}


def earnings_calendar(start: str, end: str, symbols: list[str] | None = None) -> tuple[str, dict]:
    """Earnings releases between two dates: reported ones from the filings, and
    projected ones for the periods not yet reported.

    A projection is served only from its filer's newest run, and only while its
    period is still unreported — once results for that quarter are filed, the
    release row replaces it.

    Without a symbol list each company appears once, under its primary listing
    (`discover` module): JPMorgan's release otherwise came back under JPM, its
    preferreds and two ETNs. Asked for particular symbols, the calendar answers
    under those symbols, so a holder of GOOG finds GOOG. Market cap is the
    filing-based one.
    """
    from src.api.discover import _WITH

    sym = "AND symbol IN {syms:Array(String)}" if symbols else ""
    psym = "AND p.symbol IN {syms:Array(String)}" if symbols else ""
    if symbols:
        head = ("SELECT e.symbol, e.d, e.session, e.status, e.period_end, e.fiscal_period, "
                "e.basis, c.name, m.mc")
        joins = ("LEFT JOIN (SELECT symbol, any(name) AS name FROM company_profiles FINAL "
                 "GROUP BY symbol) AS c ON c.symbol = e.symbol "
                 "LEFT JOIN mcap AS m ON m.symbol = e.symbol "
                 "ORDER BY e.d, e.symbol")
    else:
        head = ("SELECT l.symbol, e.d, e.session, e.status, e.period_end, e.fiscal_period, "
                "e.basis, l.name, m.mc")
        joins = ("INNER JOIN listing AS l ON l.cik = e.cik "
                 "LEFT JOIN mcap AS m ON m.symbol = l.symbol "
                 "ORDER BY e.d, l.symbol LIMIT 1 BY l.symbol, e.period_end")
    sql = f"""{_WITH}
{head}
FROM (
    SELECT symbol, cik, release_date AS d, session, 'reported' AS status, period_end,
           fiscal_period, toNullable(toDate('1970-01-01')) AS basis
    FROM earnings_releases FINAL
    WHERE release_date BETWEEN {{start:Date}} AND {{end:Date}} {sym}
    UNION ALL
    SELECT p.symbol, p.cik, p.expected_date, p.session, 'projected', p.period_end,
           p.fiscal_period, toNullable(p.basis_released)
    FROM earnings_projections AS p FINAL
    INNER JOIN (SELECT symbol, max(computed_at) AS run
                FROM earnings_projections GROUP BY symbol) AS n
        ON n.symbol = p.symbol AND n.run = p.computed_at
    LEFT JOIN (SELECT symbol, max(period_end) AS last_p
               FROM earnings_releases FINAL GROUP BY symbol) AS r
        ON r.symbol = p.symbol
    WHERE p.expected_date BETWEEN {{start:Date}} AND {{end:Date}} {psym}
      AND p.period_end > r.last_p + 20
) AS e
{joins}
"""
    params: dict = {"start": start, "end": end}
    if symbols:
        params["syms"] = [s.upper() for s in symbols]
    return sql, params


def earnings_dates(symbol: str, limit: int = 12) -> tuple[str, dict]:
    """A company's reported releases, newest first."""
    return ("SELECT period_end, fiscal_period, released_at, session, form, accession, "
            "inferred_period "
            "FROM earnings_releases FINAL WHERE symbol = {symbol:String} "
            "ORDER BY period_end DESC LIMIT {lim:UInt32}"), {"symbol": symbol.upper(), "lim": limit}


def earnings_releases_latest(symbol: str, limit: int = 4) -> tuple[str, dict]:
    """A company's latest releases, newest period first, with the day they reached the public.

    A foreign filer's 20-F/40-F is left out: its results went out months
    earlier on a 6-K, so the annual report's filing date is not the day the
    market learned the numbers. Those 6-K releases are rows here once the
    filer's 6-Ks are classified (form '6-K'); `six_k_quarters` fills the rest."""
    return ("SELECT period_end, fiscal_period, release_date, session, form "
            "FROM earnings_releases FINAL WHERE symbol = {symbol:String} "
            "AND form NOT IN ('20-F', '20-F/A', '40-F', '40-F/A') "
            "ORDER BY period_end DESC LIMIT {lim:UInt32}"), {"symbol": symbol.upper(), "lim": limit}


def six_k_quarters(symbol: str, limit: int = 4) -> tuple[str, dict]:
    """The quarters a foreign filer reported on 6-Ks, with the day each first
    reached EDGAR: (period_end, fp, first_filed). Comparatives come back too;
    `transform.earnings_reactions.six_k_releases` keeps each filing's newest."""
    return ("SELECT period_end, any(fp), min(first_filed) FROM financials_std FINAL "
            "WHERE symbol = {symbol:String} AND period_type = 'quarterly' AND tag LIKE '6-K:%' "
            "GROUP BY period_end ORDER BY period_end DESC LIMIT {lim:UInt32}"), \
        {"symbol": symbol.upper(), "lim": limit * 3}


def iex_closes(symbols: list[str], frm: date, to: date) -> tuple[str, dict]:
    """IEX daily closes for a few symbols, keyed through each ticker's current
    security as the ratings' prices are (`transform/ratings/prices.py`)."""
    from src.transform.ratings.prices import _IEX
    return ("SELECT symbol, dt, close FROM " + _IEX + " WHERE symbol IN {syms:Array(String)} "
            "AND dt >= {f:Date} AND dt <= {t:Date} AND close > 0 ORDER BY symbol, dt"), \
        {"syms": [x.upper() for x in symbols], "f": frm, "t": to}


def splits(symbol: str) -> tuple[str, dict]:
    """A company's recorded splits: (date, new shares per old)."""
    return ("SELECT dt, amount FROM corporate_actions FINAL WHERE symbol = {symbol:String} "
            "AND kind = 'split' AND amount > 0 ORDER BY dt"), {"symbol": symbol.upper()}


def earnings_next(symbol: str) -> tuple[str, dict]:
    """A company's projected releases for periods not yet reported, soonest first."""
    return ("SELECT p.period_end, p.fiscal_period, p.expected_date, p.session, p.method, "
            "p.basis_period_end, p.basis_released "
            "FROM earnings_projections AS p FINAL "
            "WHERE p.symbol = {symbol:String} "
            "AND p.computed_at = (SELECT max(computed_at) FROM earnings_projections "
            "WHERE symbol = {symbol:String}) "
            "AND p.period_end > (SELECT max(period_end) FROM earnings_releases FINAL "
            "WHERE symbol = {symbol:String}) + 20 "
            "ORDER BY p.expected_date"), {"symbol": symbol.upper()}


#: Description matches smaller than this are left out: a shell company can
#: describe the business it hopes to have in the same words as the real one.
BUSINESS_MIN_CAP = 500_000_000
#: ...unless the subject is small itself. A flat $500m floor left Energous
#: ($50m) with no description matches at all; the floor follows the subject
#: down to a fiftieth of its size, never below this. Under the flat floor a
#: match must show revenue in two consecutive years, which a shell does not.
SMALL_PEER_MIN_CAP = 10_000_000
_PEER_SIZE_RATIO = 50  # business_peers.SIZE_RATIO, not imported: queries stays dependency-free
_HAS_REVENUE = (" AND (c.mcap >= {flat:Float64} OR p.symbol IN ("
                "SELECT symbol FROM metric_values WHERE metric = 'revenue_growth_yoy' "
                "AND dt >= today() - 550))")


def _has_revenue(own_cap: float | None) -> str:
    """The revenue condition, only where the floor is below the flat one: for a
    subject above ~$25bn every match clears the flat floor anyway."""
    return _HAS_REVENUE if business_floor(own_cap) < BUSINESS_MIN_CAP else ""


def business_floor(own_cap: float | None) -> float:
    """The smallest market cap a description match or named competitor may have."""
    if not own_cap:
        return float(BUSINESS_MIN_CAP)
    return float(min(BUSINESS_MIN_CAP, max(own_cap / _PEER_SIZE_RATIO, SMALL_PEER_MIN_CAP)))


def business_peers(symbol: str, limit: int = 30, own_cap: float | None = None,
                   left_out: LeftOut = LEFT_OUT) -> tuple[str, dict]:
    """Companies whose filed business description reads like this one's,
    most similar first, one ticker per issuer (the largest), the subject's own
    issuer excluded."""
    sql = (
        "WITH me AS (SELECT cik FROM company_profiles WHERE symbol = {symbol:String} LIMIT 1), "
        + _caps(left_out.non_common) + ", "
        # The newest BUILD only, across the table: a pair that dropped out of
        # this week's matches keeps its row from an earlier build, and a
        # company whose description stopped being usable keeps all of them
        # (FedEx kept a 0.88 match to Clorox from a contents page).
        "b AS (SELECT peer, similarity AS sim FROM business_peers FINAL "
        "      WHERE symbol = {symbol:String} "
        "        AND computed_at = (SELECT max(computed_at) FROM business_peers)) "
        "SELECT symbol, name, sic, industry, sector, mcap, cik, sim FROM ("
        "  SELECT p.symbol AS symbol, p.name AS name, p.sic AS sic, p.industry AS industry, "
        "         p.sector AS sector, c.mcap AS mcap, p.cik AS cik, b.sim AS sim, "
        "         row_number() OVER (PARTITION BY p.cik ORDER BY c.mcap DESC) AS rn "
        "  FROM b INNER JOIN company_profiles AS p ON p.symbol = b.peer "
        "  INNER JOIN caps AS c ON c.symbol = p.symbol "
        "  WHERE c.mcap >= {floor:Float64}" + _has_revenue(own_cap) + " "
        "    AND (p.cik = 0 OR p.cik != (SELECT cik FROM me))"
        ") WHERE rn = 1 ORDER BY sim DESC LIMIT {lim:UInt32}"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit, "floor": business_floor(own_cap),
                 "flat": float(BUSINESS_MIN_CAP)}


def named_competitors(symbol: str, limit: int = 300, own_cap: float | None = None,
                      left_out: LeftOut = LEFT_OUT) -> tuple[str, dict]:
    """The listed companies this one names as competitors in its newest 10-K
    (`named` = 1), then those whose 10-K names it (0), one ticker per issuer
    (the largest), most often named first. The limit is generous because the
    size filter comes after, in merge_peers: Alphabet's 30 most frequent
    namers left Meta out."""
    sql = (
        "WITH me AS (SELECT cik FROM company_profiles WHERE symbol = {symbol:String} LIMIT 1), "
        + _caps(left_out.non_common) + ", "
        # The newest build only, as for business_peers: a competitor dropped
        # from this year's 10-K keeps its row from an earlier build.
        "latest AS (SELECT max(computed_at) FROM named_competitors), "
        "n AS (SELECT competitor_cik AS other, 1 AS named, mentions FROM named_competitors FINAL "
        "      WHERE cik = (SELECT cik FROM me) AND computed_at = (SELECT * FROM latest) "
        "      UNION ALL "
        "      SELECT cik AS other, 0 AS named, mentions FROM named_competitors FINAL "
        "      WHERE competitor_cik = (SELECT cik FROM me) AND computed_at = (SELECT * FROM latest)), "
        "nn AS (SELECT other, max(named) AS named, sum(mentions) AS mentions FROM n GROUP BY other) "
        "SELECT symbol, name, sic, industry, sector, mcap, cik, named, mentions FROM ("
        "  SELECT p.symbol AS symbol, p.name AS name, p.sic AS sic, p.industry AS industry, "
        "         p.sector AS sector, c.mcap AS mcap, p.cik AS cik, nn.named AS named, "
        "         nn.mentions AS mentions, "
        "         row_number() OVER (PARTITION BY p.cik ORDER BY c.mcap DESC, "
        "                            length(p.symbol) ASC) AS rn "
        "  FROM nn INNER JOIN company_profiles AS p ON p.cik = nn.other "
        "  INNER JOIN caps AS c ON c.symbol = p.symbol "
        "  WHERE c.mcap >= {floor:Float64}" + _has_revenue(own_cap) + " "
        "    AND p.cik != (SELECT cik FROM me)"
        ") WHERE rn = 1 ORDER BY named DESC, mentions DESC, mcap DESC LIMIT {lim:UInt32}"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit, "floor": business_floor(own_cap),
                 "flat": float(BUSINESS_MIN_CAP)}


def public_closes(symbol: str, interval: str = "day",
                  since: str | None = None) -> tuple[str, dict]:
    """Closing prices from the SEC's fails-to-deliver files, dated by trading day.

    The only daily US equity price on the platform that may be resold: the SEC
    publishes it, so it is public domain. Each row's PRICE is the close of the
    weekday BEFORE its settlement date (see `fails_to_deliver`), so that is the
    date returned here. Several CUSIPs can carry one symbol on one day; their
    median is taken, and non-positive prices — placeholders — are dropped.

    `interval="week"` keeps the last close of each week, dated by the day it
    was struck rather than the week's start, so a point is never a price
    claimed for a day it did not trade. Weekly is the honest granularity for
    most names: across the last year this covers three quarters of weeks for
    liquid stocks, against a third of days.

    As traded, never split-adjusted, and gaps stay gaps.
    """
    params: dict = {"symbol": symbol.upper()}
    floor = ""
    if since:
        floor = " AND settlement_date >= {since:Date}"
        params["since"] = since
    daily = ("SELECT if(toDayOfWeek(settlement_date) = 1, settlement_date - 3, "
             "settlement_date - 1) AS dt, median(price) AS close "
             "FROM fails_to_deliver "
             "WHERE symbol = {symbol:String} AND price > 0" + floor + " "
             "GROUP BY dt")
    if interval == "week":
        sql = ("SELECT max(dt) AS d, argMax(close, dt) AS c FROM (" + daily + ") "
               "GROUP BY toStartOfWeek(dt, 1) ORDER BY d")
    else:
        sql = "SELECT dt, close FROM (" + daily + ") ORDER BY dt"
    return sql, params


_FAIR_VALUE_COLS = ("symbol, source, review_id, payload, fair_value, upside_pct, verdict, "
                    "confidence, reliable, model_version, vq_score, vq_fifth, computed_at")


def fair_values(symbols: list[str], source: str) -> tuple[str, dict]:
    """Latest fair-value row per symbol for one source; tombstoned symbols are absent.
    FINAL collapses to the newest computed_at first, then `deleted = 0` hides a tombstone."""
    return (f"SELECT {_FAIR_VALUE_COLS} FROM fair_values FINAL "
            "WHERE symbol IN {symbols:Array(String)} AND source = {source:String} AND deleted = 0 "
            "ORDER BY symbol",
            {"symbols": [s.upper() for s in symbols], "source": source})


def value_quality(limit: int, max_age_days: int, model_version: int) -> tuple[str, dict]:
    """Scored, reliable, current-model fair values (the model's own, never a review's)
    computed within max_age_days,
    best vq_score first, upside breaking ties."""
    return (f"SELECT {_FAIR_VALUE_COLS} FROM fair_values FINAL "
            "WHERE deleted = 0 AND source = 'model' AND vq_score IS NOT NULL AND reliable = 1 "
            "AND model_version = {model_version:UInt16} "
            "AND computed_at >= now() - toIntervalDay({max_age_days:UInt32}) "
            "ORDER BY vq_score DESC, upside_pct DESC NULLS LAST, symbol LIMIT {limit:UInt32}",
            {"model_version": model_version, "max_age_days": max_age_days, "limit": limit})


_AI_REVIEW_COLS = ("review_id, symbol, model, status, started_at, finished_at, price_at_review, "
                   "used_restricted_inputs, result, usage, cost_usd, step_timings, error")


def ai_reviews(symbol: str, limit: int, status: str | None) -> tuple[str, dict]:
    """A symbol's newest reviews (one row per review_id after FINAL), optionally by status."""
    flt = " AND status = {status:String}" if status else ""
    params: dict = {"symbol": symbol.upper(), "limit": limit}
    if status:
        params["status"] = status
    return (f"SELECT {_AI_REVIEW_COLS} FROM ai_reviews FINAL WHERE symbol = {{symbol:String}}{flt} "
            "ORDER BY started_at DESC LIMIT {limit:UInt32}", params)


def ai_review_timings(model: str, limit: int) -> tuple[str, dict]:
    """Step timings of the last `limit` finished reviews by one model."""
    return ("SELECT step_timings FROM ai_reviews FINAL WHERE model = {model:String} "
            "AND status = 'done' ORDER BY started_at DESC LIMIT {limit:UInt32}",
            {"model": model, "limit": limit})


def macro_points(series_ids: list[str], frm: date, to: date) -> tuple[str, dict]:
    """Every vintage of the given macro series' periods in [frm, to]."""
    return ("SELECT series_id, period, vintage, value, released_at, vintage_known "
            "FROM macro_observations FINAL WHERE series_id IN {ids:Array(String)} "
            "AND period >= {frm:Date} AND period <= {to:Date} ORDER BY series_id, period, vintage"), \
        {"ids": list(series_ids), "frm": frm, "to": to}


# ── compare-overlap (routes/data.py: compare_overlap) ────────────────────────

def overlap_ciks(symbols: list[str]) -> tuple[str, dict]:
    """Each symbol's issuer."""
    return ("SELECT symbol, any(cik) FROM company_profiles FINAL "
            "WHERE symbol IN {syms:Array(String)} GROUP BY symbol"), \
        {"syms": [s.upper() for s in symbols]}


def overlap_market_labels(ciks: list[int]) -> tuple[str, dict]:
    """Every stored label -> market row of these issuers, the newest per label.
    Stale rows (labels a filing no longer reports) are never deleted, so the
    caller keeps only the labels of each company's current split."""
    return ("SELECT cik, kind, label, argMax(market, computed_at) FROM segment_markets "
            "WHERE cik IN {ciks:Array(UInt64)} GROUP BY cik, kind, label"), {"ciks": ciks}


def overlap_annual_breakdown(ciks: list[int]) -> tuple[str, dict]:
    """Annual revenue totals, segments, products and regions of these issuers' recent
    10-Ks, newest filing first, in `revenue_breakdown.summary`'s row shape
    after the leading cik."""
    return ("SELECT cik, accession, form, filed, label, kind, member, parent, scope, value, tag, "
            "period_start, period_end, toInt32(months), currency, step "
            "FROM revenue_breakdown FINAL WHERE cik IN {ciks:Array(UInt64)} AND months = 12 "
            "AND kind IN ('total', 'segment', 'product', 'geography') AND filed >= today() - 800 "
            "ORDER BY cik, filed DESC, accession, seq"), {"ciks": ciks}


def overlap_filers(symbols: list[str]) -> tuple[str, dict]:
    """13F filers per symbol and quarter, about the last two years."""
    return ("SELECT symbol, period_end, uniqExact(holder_cik) FROM institutional_holdings "
            "WHERE symbol IN {syms:Array(String)} AND period_end >= today() - 760 "
            "GROUP BY symbol, period_end"), {"syms": [s.upper() for s in symbols]}


def overlap_holders(a: str, b: str, quarter) -> tuple[str, dict]:
    """Institutions holding `a`, holding `b`, and holding both at `quarter`."""
    return ("SELECT countIf(ha), countIf(hb), countIf(ha AND hb) FROM ("
            "  SELECT holder_cik, max(symbol = {a:String}) AS ha, max(symbol = {b:String}) AS hb "
            "  FROM institutional_holdings "
            "  WHERE symbol IN ({a:String}, {b:String}) AND period_end = {q:Date} "
            "  GROUP BY holder_cik)"), {"a": a.upper(), "b": b.upper(), "q": quarter}


def overlap_named(ciks: list[int]) -> tuple[str, dict]:
    """Mentions of one of these issuers in another's 10-K competition
    section, newest build only (as `named_competitors`)."""
    return ("SELECT cik, competitor_cik, mentions FROM named_competitors FINAL "
            "WHERE computed_at = (SELECT max(computed_at) FROM named_competitors) "
            "AND cik IN {ciks:Array(UInt64)} AND competitor_cik IN {ciks:Array(UInt64)}"), \
        {"ciks": ciks}


def overlap_named_built(ciks: list[int]) -> tuple[str, dict]:
    """Which of these issuers have rows (name anyone) in the newest
    `named_competitors` build; for the others, 0 mentions means unknown."""
    return ("SELECT DISTINCT cik FROM named_competitors FINAL "
            "WHERE computed_at = (SELECT max(computed_at) FROM named_competitors) "
            "AND cik IN {ciks:Array(UInt64)}"), {"ciks": ciks}


def overlap_etfs(symbols: list[str]) -> tuple[str, dict]:
    """Funds holding any of these symbols at the fund's latest N-PORT period:
    (fund series, fund name, symbol, percent of net assets)."""
    held = ("SELECT DISTINCT fund_series_id FROM etf_holdings "
            "WHERE holding_ticker IN {syms:Array(String)}")
    return (f"WITH latest AS ({_latest_period(held)}) "
            "SELECT h.fund_series_id, any(h.fund_name), h.holding_ticker, sum(h.pct) "
            "FROM etf_holdings AS h FINAL "
            "INNER JOIN latest AS l "
            "  ON l.fund_series_id = h.fund_series_id AND l.pe = h.period_end "
            "WHERE h.holding_ticker IN {syms:Array(String)} "
            "GROUP BY h.fund_series_id, h.holding_ticker"), {"syms": [s.upper() for s in symbols]}


def overlap_descriptions(ciks: list[int]) -> tuple[str, dict]:
    """Every stored business description of these issuers."""
    return ("SELECT cik, description, filed FROM company_narrative FINAL "
            "WHERE cik IN {ciks:Array(UInt64)}"), {"ciks": ciks}


def description_frequencies(terms: list[str]) -> tuple[str, dict]:
    """Document frequencies of `terms` from the newest description_terms
    build, and how many descriptions it counted."""
    return ("SELECT term, df, docs FROM description_terms FINAL "
            "WHERE computed_at = (SELECT max(computed_at) FROM description_terms) "
            "AND term IN {terms:Array(String)}"), {"terms": terms}


def policy_impacts(symbol: str) -> tuple[str, dict]:
    """The measures read against a company's latest assessment, with what each
    was found to mean for it."""
    return ("SELECT e.id, e.source, e.title, e.url, e.published, e.stage, e.stage_date, "
            "e.effective_date, e.delay_days, e.status, e.mechanism, e.direction, e.novelty, e.summary, e.quote, "
            "i.country, i.share, i.band, i.stated_pct, i.excluded, i.quote, i.reason, i.filing, "
            "i.filing_url, i.period_end, i.updated_at "
            "FROM (SELECT * FROM policy_impacts FINAL WHERE cik IN "
            "(SELECT cik FROM company_profiles WHERE symbol = {symbol:String})) AS i "
            "INNER JOIN (SELECT * FROM policy_events FINAL) AS e ON e.id = i.event_id "
            "WHERE i.basis = (SELECT argMax(basis, updated_at) FROM policy_impacts WHERE cik IN "
            "(SELECT cik FROM company_profiles WHERE symbol = {symbol:String}))",
            {"symbol": symbol})


def country_risk() -> tuple[str, dict]:
    """Each country's latest month of the geopolitical risk index."""
    return ("SELECT country, argMax(percentile, (month, updated_at)), max(month) "
            "FROM country_risk GROUP BY country"), {}


def policy_geography(symbol: str) -> tuple[str, dict]:
    """A company's revenue by country, for `policy_impact.exposures`."""
    return ("SELECT cik, accession, filed, toString(kind), member, label, value, period_end, "
            "toInt32(months) FROM revenue_breakdown FINAL WHERE cik IN "
            "(SELECT cik FROM company_profiles WHERE symbol = {symbol:String}) "
            "AND filed >= today() - 450 AND kind IN ('total', 'geography')", {"symbol": symbol})

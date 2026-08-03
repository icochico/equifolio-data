"""Parameterized ClickHouse queries for the v1 API.

Pure SQL builders returning (sql, params) with clickhouse-connect `{name:Type}`
placeholders — never string-interpolate user input. Fully unit-testable; the route
handlers pass these to the client.
"""
from __future__ import annotations


def metric_series(symbol: str, metric: str, since: str | None = None) -> tuple[str, dict]:
    params = {"symbol": symbol.upper(), "metric": metric}
    floor = ""
    if since:
        floor = " AND dt >= {since:Date}"
        params["since"] = since
    sql = ("SELECT dt, value FROM metric_values "
           "WHERE symbol = {symbol:String} AND metric = {metric:String}"
           f"{floor} ORDER BY dt")
    return sql, params


def statements(symbol: str, statement: str, period_type: str,
               since: str | None = None) -> tuple[str, dict]:
    params = {"symbol": symbol.upper(), "statement": statement, "ptype": period_type}
    floor = ""
    if since:
        floor = " AND period_end >= {since:Date}"
        params["since"] = since
    sql = ("SELECT period_end, field, value FROM financials_std "
           "WHERE symbol = {symbol:String} AND statement = {statement:String} "
           "AND period_type = {ptype:String}"
           f"{floor} ORDER BY period_end DESC, field")
    return sql, params


def eod(symbol: str, frm: str, to: str, since: str | None = None) -> tuple[str, dict]:
    # history windowing: clamp the start to the plan's floor
    if since and since > frm:
        frm = since
    sql = (
        "SELECT dt, open, high, low, close, volume, adj_close FROM eod_bars "
        "WHERE symbol = {symbol:String} AND dt >= {frm:Date} AND dt <= {to:Date} "
        "ORDER BY dt"
    )
    return sql, {"symbol": symbol.upper(), "frm": frm, "to": to}


def latest_metric_value(symbol: str, metric: str) -> tuple[str, dict]:
    """The most recent value of a metric for a symbol (for /explain)."""
    sql = (
        "SELECT dt, value, period_type FROM metric_values "
        "WHERE symbol = {symbol:String} AND metric = {metric:String} "
        "ORDER BY dt DESC LIMIT 1"
    )
    return sql, {"symbol": symbol.upper(), "metric": metric}


def fact_provenance(symbol: str, fields: list[str], as_of: str | None = None) -> tuple[str, dict]:
    """Latest-filed value of each standardized fact behind a metric, with the source
    us-gaap tag and filing date. `as_of` restricts to periods at/before a date."""
    params: dict = {"symbol": symbol.upper(), "fields": fields}
    cutoff = ""
    if as_of:
        cutoff = " AND period_end <= {as_of:Date}"
        params["as_of"] = as_of
    # NB: alias the max() as `filed_at`, not `filed` — an alias shadowing the column
    # makes ClickHouse read the sibling argMax(..., filed) as a nested aggregate.
    sql = (
        "SELECT field, argMax(value, filed) AS value, period_end, "
        "max(filed) AS filed_at, argMax(tag, filed) AS tag "
        "FROM financials_std "
        "WHERE symbol = {symbol:String} AND field IN {fields:Array(String)} "
        f"AND period_type = 'quarterly'{cutoff} "
        "GROUP BY field, period_end "
        "ORDER BY period_end DESC, field "
        "LIMIT {lim:UInt32}"
    )
    params["lim"] = max(len(fields), 1) * 4
    return sql, params


def rank(metric: str, limit: int = 50, offset: int = 0, desc: bool = True) -> tuple[str, dict]:
    """Symbols ranked by a metric's latest value (argMax over dt)."""
    order = "DESC" if desc else "ASC"
    sql = (
        "SELECT symbol, argMax(value, dt) AS v FROM metric_values "
        "WHERE metric = {metric:String} GROUP BY symbol HAVING v IS NOT NULL "
        f"ORDER BY v {order} LIMIT {{lim:UInt32}} OFFSET {{off:UInt32}}"
    )
    return sql, {"metric": metric, "lim": limit, "off": offset}


def compare(symbols: list[str], metrics: list[str]) -> tuple[str, dict]:
    """Latest value of each metric for each symbol (a symbol x metric matrix)."""
    sql = (
        "SELECT symbol, metric, argMax(value, dt) AS v FROM metric_values "
        "WHERE symbol IN {syms:Array(String)} AND metric IN {mets:Array(String)} "
        "GROUP BY symbol, metric"
    )
    return sql, {"syms": [s.upper() for s in symbols], "mets": metrics}


# op token -> ClickHouse comparison (SQL is built here, never from user text).
SCREEN_OPS = {"gte": ">=", "lte": "<=", "gt": ">", "lt": "<", "eq": "="}


def screen(filters: list[tuple[str, str, float]], order_by: str | None = None,
           desc: bool = True, limit: int = 50, offset: int = 0) -> tuple[str, dict, list[str]]:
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
        select_pivot.append(f"argMaxIf(value, dt, metric = {{m{i}:String}}) AS c{i}")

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
        f"WHERE metric IN ({in_list}) GROUP BY symbol) "
        f"WHERE {' AND '.join(conds)} "
        f"ORDER BY {order_col} {'DESC' if desc else 'ASC'} "
        f"LIMIT {{lim:UInt32}} OFFSET {{off:UInt32}}"
    )
    return sql, params, metrics


def holders(symbol: str, limit: int = 25) -> tuple[str, dict]:
    # latest reported quarter's largest institutional holders
    sql = (
        "SELECT holder_name, holder_cik, shares, value FROM institutional_holdings "
        "WHERE symbol = {symbol:String} "
        "AND period_end = (SELECT max(period_end) FROM institutional_holdings "
        "                  WHERE symbol = {symbol:String}) "
        "ORDER BY value DESC LIMIT {lim:UInt32}"
    )
    return sql, {"symbol": symbol.upper(), "lim": limit}

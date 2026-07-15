"""Parameterized ClickHouse queries for the v1 API.

Pure SQL builders returning (sql, params) with clickhouse-connect `{name:Type}`
placeholders — never string-interpolate user input. Fully unit-testable; the route
handlers pass these to the client.
"""
from __future__ import annotations


def metric_series(symbol: str, metric: str) -> tuple[str, dict]:
    sql = (
        "SELECT dt, value FROM metric_values "
        "WHERE symbol = {symbol:String} AND metric = {metric:String} "
        "ORDER BY dt"
    )
    return sql, {"symbol": symbol.upper(), "metric": metric}


def statements(symbol: str, statement: str, period_type: str) -> tuple[str, dict]:
    sql = (
        "SELECT period_end, field, value FROM financials_std "
        "WHERE symbol = {symbol:String} AND statement = {statement:String} "
        "AND period_type = {ptype:String} "
        "ORDER BY period_end DESC, field"
    )
    return sql, {"symbol": symbol.upper(), "statement": statement, "ptype": period_type}


def eod(symbol: str, frm: str, to: str) -> tuple[str, dict]:
    sql = (
        "SELECT dt, open, high, low, close, volume, adj_close FROM eod_bars "
        "WHERE symbol = {symbol:String} AND dt >= {frm:Date} AND dt <= {to:Date} "
        "ORDER BY dt"
    )
    return sql, {"symbol": symbol.upper(), "frm": frm, "to": to}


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

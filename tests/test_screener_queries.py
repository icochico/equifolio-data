"""Screener/rank SQL builders + catalog (pure)."""
from __future__ import annotations

from src.api import catalog, queries


def test_catalog_has_metrics_and_scores_not_facts():
    ids = catalog.metric_ids()
    assert {"roe", "net_margin", "profitability_score"} <= ids
    assert "revenue" not in ids            # a fact, excluded
    assert catalog.catalog()["roe"]["category"] == "profitability"


def test_rank_builder():
    sql, params = queries.rank("roe", limit=10, desc=True)
    assert "argMax(value, (dt, period_type = 'ttm'))" in sql and "ORDER BY v DESC" in sql
    assert params == {"metric": "roe", "lim": 10, "off": 0}
    asc, _ = queries.rank("pe_ratio", desc=False)
    assert "ORDER BY v ASC" in asc


def test_screen_builder_pivots_and_binds():
    filters = [("roe", "gte", 15.0), ("pe_ratio", "lte", 20.0)]
    sql, params, metrics = queries.screen(filters, order_by="roe", desc=True, limit=25)

    assert metrics == ["roe", "pe_ratio"]                 # column order for the route
    # names + thresholds are bound params, not inlined
    assert params["m0"] == "roe" and params["m1"] == "pe_ratio"
    assert params["v0"] == 15.0 and params["v1"] == 20.0 and params["lim"] == 25
    # filters compiled to positional columns with the right operators
    assert "c0 >= {v0:Float64}" in sql and "c1 <= {v1:Float64}" in sql
    assert "argMaxIf(toNullable(value), (dt, period_type = 'ttm'), metric = {m0:String}) AS c0" in sql
    assert "ORDER BY c0 DESC" in sql
    # no user string as SQL identifier (the latest-value filter's own registry lists aside)
    assert "roe" not in sql.replace(queries._latest_grid(), "")


def test_since_windowing_on_series_builders():
    sql, params = queries.metric_series("AAPL", "roe", since="2025-01-01")
    assert "dt >= {since:Date}" in sql and params["since"] == "2025-01-01"
    # no since -> no floor clause
    sql2, params2 = queries.metric_series("AAPL", "roe")
    assert "since" not in sql2 and "since" not in params2
    # eod clamps the start up to the floor
    _, p = queries.eod("AAPL", "2010-01-01", "2025-12-31", since="2024-01-01")
    assert p["frm"] == "2024-01-01"


def test_pagination_and_compare_builders():
    sql, params = queries.rank("roe", limit=20, offset=40)
    assert "LIMIT {lim:UInt32} OFFSET {off:UInt32}" in sql
    assert params["lim"] == 20 and params["off"] == 40

    sql, params, _ = queries.screen([("roe", "gte", 15.0)], limit=10, offset=30)
    assert "LIMIT {lim:UInt32} OFFSET {off:UInt32}" in sql and params["off"] == 30

    sql, params = queries.compare(["aapl", "msft"], ["roe", "net_margin"])
    assert "symbol IN {syms:Array(String)}" in sql
    assert params["syms"] == ["AAPL", "MSFT"] and params["mets"] == ["roe", "net_margin"]

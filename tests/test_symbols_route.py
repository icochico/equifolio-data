"""The SEC-derived symbol master."""
from __future__ import annotations

from src.api import queries


def test_both_lineages_are_merged_not_concatenated():
    """Invesco's QQQ trust is a registrant with SEC submissions *and* a fund
    share class. A master that lists it twice is simply wrong."""
    sql, _ = queries.symbols()
    assert "FROM company_profiles" in sql
    assert "FROM fund_tickers" in sql
    assert "GROUP BY symbol" in sql, "one row per symbol, not one per lineage"


def test_a_real_exchange_beats_the_blank_a_share_class_carries():
    sql, _ = queries.symbols()
    assert "argMax(exchange, (has_operating_sic, exchange != ''))" in sql


def test_the_fund_file_settles_a_symbol_only_when_no_operating_sic_exists():
    """QQQ is an ETF even though it also files submissions — it carries no SIC.

    But the fund file cannot be the last word, because tickers collide: SpaceX
    (SPCX, SIC 7370, Nasdaq) shares its ticker with a fund share class, was
    labelled `Fund` by the four-letters-ending-in-X shape test, and vanished
    from every `Stock,ETF` listing — it could not be found in search at all.
    """
    sql, _ = queries.symbols()
    # min() still resolves the trust case...
    assert "min(asset_type)" in sql
    # ...but an operating SIC outranks it.
    assert "if(max(has_operating_sic), 'Stock', min(asset_type))" in sql
    assert "sic != '' AS has_operating_sic" in sql


def test_a_mutual_fund_class_is_told_from_an_etf_by_ticker_shape():
    """A US mutual-fund class ticker is five characters ending in X; anything
    else in the fund lineage is exchange-traded."""
    sql, _ = queries.symbols()
    assert "match(f.ticker, '^[A-Z]{4,5}X$'), 'Fund', 'ETF'" in sql


def test_filters_apply_after_the_merge():
    """Filtering the union would drop a company's row and leave the
    blank-exchange fund row behind, mislabelling it."""
    sql, params = queries.symbols(exchange="NYSE")
    assert " HAVING " in sql and " WHERE exchange" not in sql
    assert params["exchange"] == "NYSE"


def test_asset_types_narrow_the_result():
    sql, params = queries.symbols(asset_types=["Stock", "ETF"])
    assert "asset_type IN {types:Array(String)}" in sql
    assert params["types"] == ["Stock", "ETF"]


def test_both_filters_combine():
    sql, params = queries.symbols(exchange="Nasdaq", asset_types=["Stock"])
    assert sql.count(" HAVING ") == 1 and " AND " in sql
    assert params["exchange"] == "Nasdaq" and params["types"] == ["Stock"]


def test_no_filter_means_no_having_clause():
    sql, params = queries.symbols()
    assert "HAVING" not in sql
    assert set(params) == {"lim"}


def test_a_ticker_collision_does_not_rename_the_company():
    """`max(name)` took whichever string sorted last.

    SpaceX (SPCX) collides with a fund share class and came back named "The SPAC
    and New Issue ETF" — the fund's name, on the company's row, in the master
    listing that search reads.
    """
    sql, _ = queries.symbols()
    assert "argMax(name, (has_operating_sic, name != ''))" in sql
    assert "max(name) AS name" not in sql
    # The listing venue follows the same rule.
    assert "argMax(exchange, (has_operating_sic, exchange != ''))" in sql


def test_a_four_letter_ticker_ending_in_x_is_an_etf_not_a_mutual_fund():
    """A US mutual-fund class ticker is FIVE characters ending in X. Treating
    any ticker ending in X as a fund buried 331 real ETFs — SPRX, ACWX, SOXX —
    and a picker showing Stock and ETF never saw them."""
    sql, _ = queries.symbols()
    assert "match(f.ticker, '^[A-Z]{4,5}X$'), 'Fund', 'ETF'" in sql
    assert "NOT endsWith(f.ticker, 'X')" not in sql


def test_a_fund_is_named_from_one_row_per_series_not_every_holding():
    """The fund lineage joined every etf_holdings row, millions of them, to
    each share class only to take one name."""
    sql, _ = queries.symbols()
    assert ("LEFT JOIN (SELECT fund_series_id, any(fund_name) AS series_name FROM etf_holdings "
            "WHERE fund_name != '' GROUP BY fund_series_id) AS h") in sql


def test_the_symbol_master_is_cached(monkeypatch):
    import pytest
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from src.api import auth, cache, deps, keys
    from src.api.main import app

    store: dict = {}
    monkeypatch.setattr(cache, "get", lambda k: store.get(k))
    monkeypatch.setattr(cache, "set", lambda k, v, ttl=300: store.__setitem__(k, v))
    calls = []

    class Ch:
        def query(self, sql, parameters=None):
            calls.append(sql)
            return type("R", (), {"result_rows": [("AAPL", "Apple Inc.", "Nasdaq", "Stock")]})()

    app.dependency_overrides[deps.get_client] = lambda: Ch()
    try:
        key, h = auth.mint_key()
        keys.store(h, "pro", "pro@example.com")
        for _ in range(2):
            r = TestClient(app).get("/v1/symbols", headers={"X-API-Key": key})
            assert r.json()["symbols"][0]["symbol"] == "AAPL"
    finally:
        app.dependency_overrides.pop(deps.get_client, None)
    assert len(calls) == 1


def test_the_symbol_master_runs_and_names_a_fund_from_its_holdings():
    import glob
    import re

    import pytest
    chdb = pytest.importorskip("chdb")
    s = chdb.session.Session()
    s.query("DROP DATABASE IF EXISTS symmaster")
    s.query("CREATE DATABASE symmaster ENGINE = Atomic")
    s.query("USE symmaster")
    try:
        for f in sorted(glob.glob("src/db/clickhouse/ddl/*.sql")):
            txt = "\n".join(line.split("--")[0] for line in open(f).read().splitlines())
            for st in txt.split(";"):
                if re.search(r"CREATE TABLE IF NOT EXISTS "
                             r"(etf_holdings|fund_tickers|company_profiles)\b", st):
                    s.query(st)
        s.query("INSERT INTO fund_tickers (ticker, series_id) VALUES ('VOO', 'S1')")
        s.query("INSERT INTO etf_holdings (fund_series_id, fund_name) "
                "VALUES ('S1', ''), ('S1', 'Vanguard 500')")
        sql, _ = queries.symbols()
        out = str(s.query(sql.replace("{lim:UInt32}", "10"), "TSV")).strip()
        assert out.split("\t") == ["VOO", "Vanguard 500", "", "ETF"]
    finally:
        s.query("DROP DATABASE IF EXISTS symmaster")

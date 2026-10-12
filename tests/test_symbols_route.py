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

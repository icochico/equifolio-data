"""Tier-2 valuation executors: price x latest-filed fundamentals via ASOF join."""
from __future__ import annotations

import executors as E
import pytest

TIER2 = [
    "market_cap", "enterprise_value", "pe_ratio", "ev_ebitda", "ev_revenue",
    "price_to_sales", "price_to_book", "price_to_fcf", "fcf_yield",
    "dividend_yield", "altman_z_score",
]


def test_all_tier2_render_with_asof_lookahead_guard() -> None:
    for mid in TIER2:
        sql = E.render(mid)
        assert f"AS {mid}" in sql
        assert "ASOF LEFT JOIN (" in sql and "FROM fundamentals_snapshot" in sql
        assert "p.dt >= f.filed" in sql  # only fundamentals known by the price date


def test_a_filing_date_resolves_to_its_latest_period() -> None:
    # Several fiscal years filed on one date (a 20-F's comparatives) must not
    # tie in the ASOF join: the latest period reported on that date wins.
    sql = E.render("price_to_sales")
    assert "ORDER BY symbol, filed, period_end DESC" in sql
    assert "LIMIT 1 BY symbol, filed" in sql


R = "if(r.ratio > 0, r.ratio, 1)"


def test_pe_guards_negative_earnings() -> None:
    assert (f"if(f.ttm_eps > 0, p.close / (f.ttm_eps / {E._K('f.shares_filed')} * {R}), NULL)"
            in E.render("pe_ratio"))


def test_ev_uses_market_cap_plus_net_debt() -> None:
    ev = E.render("enterprise_value")
    assert (f"(p.close * {E._SH} / {R}) + "
            "coalesce(f.net_debt, 0 - coalesce(f.cash_and_equivalents, 0) - coalesce(f.short_term_investments, 0))") in ev


def test_a_filer_with_no_debt_line_still_has_an_enterprise_value() -> None:
    # The market snapshot's rule: no debt filed is debt-free, so EV is the
    # market cap less cash. The bare net_debt blanked EV for Doximity.
    for mid in ("enterprise_value", "ev_ebitda", "ev_revenue"):
        assert ("coalesce(f.net_debt, 0 - coalesce(f.cash_and_equivalents, 0)"
                " - coalesce(f.short_term_investments, 0))") in E.render(mid), mid


def test_valuation_puts_price_and_fundamentals_on_one_security() -> None:
    # An ADS price is per depositary share; the 20-F's share count and EPS are
    # per ordinary share. Every Tier-2 metric reads the ratio, and a symbol with
    # no row (LEFT JOIN default 0) is ratio 1.
    for mid in TIER2:
        sql = E.render(mid)
        assert "LEFT JOIN (" in sql and "FROM adr_ratios" in sql, mid
    assert f"/ {R}" in E.render("market_cap")


def test_ownership_scales_adr_holdings_to_ordinary_shares() -> None:
    sql = E.render("institutional_ownership_pct")
    assert "a.insh * if(adr.ratio > 0, adr.ratio, 1) AS num" in sql


def test_ownership_interpolates_the_share_count_to_the_quarter_end() -> None:
    """Viavi's count was 233.9M on 25 April 2026 and 246.7M on 28 July: June's
    13F shares read as 103.4% of April's count, 99.6% of the interpolated one."""
    sql = E.render("institutional_ownership_pct")
    assert "ASOF LEFT JOIN so AS n" in sql and "a.period_end < n.period_end" in sql
    assert "dateDiff('day', a.period_end, n.period_end) <= 120" in sql


def test_altman_z_has_five_terms() -> None:
    sql = E.render("altman_z_score")
    for coef in ["1.2 *", "1.4 *", "3.3 *", "0.6 *", "1.0 *"]:
        assert coef in sql


def test_ownership_sums_read_deduplicated_holdings() -> None:
    # Reloaded partitions leave duplicate rows until ReplacingMergeTree merges;
    # every executor summing shares must read FINAL.
    for mid in ("institutional_ownership_pct", "smart_money_score"):
        sql = E.render(mid)
        assert "institutional_holdings AS h FINAL" in sql or "institutional_holdings FINAL" in sql


def test_a_long_stale_filing_prices_nothing() -> None:
    """Advantest deregistered in 2015; priced on fiscal 2015 statements its
    P/E read 349 against today's market cap."""
    from metrics.engine import executors

    for mid in ("pe_ratio", "price_to_sales", "ev_revenue", "market_cap"):
        sql = executors.EXECUTORS[mid]()
        assert f"dateDiff('day', f.filed, p.dt) <= {executors.STALE_SNAPSHOT_DAYS}" in sql, mid


def test_a_count_only_after_the_quarter_end_still_serves() -> None:
    """Brown-Forman's only cover count is dated 31 July: with nothing on or
    before 30 June the ownership was empty."""
    sql = E.render("institutional_ownership_pct")
    assert "s.shares > 0, s.shares," in sql
    nearest_after = "n.shares > 0 AND dateDiff('day', a.period_end, n.period_end) <= 120,\n"
    assert nearest_after + "               n.shares, 0)" in sql


def test_an_issuers_classes_are_pooled_when_their_split_does_not_add_up() -> None:
    """Fox's managers held 130% of FOXA and 64% of FOX, 95% of the two."""
    sql = E.render("institutional_ownership_pct")
    assert "HAVING count() > 1 AND max(hld / den) > 1 AND sum(hld) <= sum(den)" in sql
    assert "if(c.grp > 0, c.pooled, p.num / nullIf(p.den, 0)) * 100" in sql


def test_market_value_counts_the_shares_outstanding_unless_the_cover_is_partial() -> None:
    """The larger of the diluted and cover counts priced if-converted notes
    into market cap: TMDX read 17% above its 34.7M shares outstanding (40.7M
    diluted), LEU 10%, RKLB 5%. The cover count is the market value's unless
    it lists one class of several (under 80% of the diluted count: FOX's
    placeholder, Mastercard's class A), when the diluted count stands."""
    import chdb

    def shares(dil, cov):
        return float(str(chdb.query(f"SELECT {E._value_shares(str(dil), str(cov))}", "CSV")).strip())

    assert shares(40.71e6, 34.68e6) == 34.68e6        # TMDX: the cover
    assert shares(100e6, 120e6) == 120e6              # issuance after the quarter: the cover
    assert shares(100e6, 50e6) == 100e6               # one class of several: diluted
    assert shares(100e6, 0) == 100e6                  # no cover: diluted
    # IREN's fiscal-year-end row has no diluted count (its Q4 count is in the
    # 10-K only): the cover stands, as greatest() let it; NULL lost its market cap.
    assert float(str(chdb.query(f"SELECT {E._value_shares('NULL', '394.06e6')}", "CSV")).strip()) == 394.06e6
    assert f">= {E.PARTIAL_COVER} * " in E._MC and "greatest(" not in E._SH


def test_a_convertible_issuers_diluted_count_does_not_make_its_cover_look_partial() -> None:
    """Core Scientific, 10-Q for Q3 2026 (0001839341-26-000030): 322,236,200
    shares on the cover, 327.7M weighted basic, 469.0M weighted diluted (the
    convertible notes if-converted in a profitable quarter). The cover is
    69% of diluted, so the old rule took 469.0M: $5.97bn at $12.72 against
    $4.10bn. Against the basic count the cover stands."""
    import chdb

    def shares(dil, cov, basic):
        sql = f"SELECT {E._value_shares(str(dil), str(cov), str(basic))}"
        return float(str(chdb.query(sql, "CSV")).strip())

    assert shares(469.006e6, 322.2362e6, 327.7e6) == 322.2362e6     # CORZ: the cover
    # CoreWeave: the cover's 551.5M counts every class; basic is the same.
    assert shares(551e6, 551.536602e6, 551e6) == 551.536602e6
    # A one-class cover is still partial against the basic count: the diluted count.
    assert shares(100e6, 50e6, 99e6) == 100e6
    # No basic filed: the diluted count is the test, as before.
    assert shares(469.006e6, 322.2362e6, "NULL") == 469.006e6
    # Partial cover, no diluted: the basic count, not NULL.
    assert shares("NULL", 50e6, 99e6) == 99e6
    assert "f.weighted_basic" in E._SH


def test_the_snapshot_carries_the_basic_count_under_the_units_guard() -> None:
    from src.load import compute as C
    q = C._quarterly_snapshot_sql()
    assert "AS weighted_basic" in q and "'shares_basic'" in q
    assert "AS weighted_basic" in C._annual_year_sql("SELECT ''")


def test_a_stale_cover_gives_way_only_to_a_higher_count_that_exists() -> None:
    """Nebius: cover 253.0M two quarters older than the 280.4M basic count of
    its Q2 2026 6-K: the basic count. A stale cover with no count beside it
    (On Holding's 6-K quarters file none) stands; NULL must not erase it."""
    import chdb

    def shares(dil, cov, basic, stale):
        sql = f"SELECT {E._value_shares(str(dil), str(cov), str(basic), stale)}"
        out = str(chdb.query(sql, "CSV")).strip()
        return None if out in ("\\N", "") else float(out)

    assert shares(280381615, 253016971, 280381615, "1") == 280381615
    assert shares(280381615, 253016971, 280381615, "0") == 253016971
    assert shares("NULL", 296873353, "NULL", "1") == 296873353       # ONON
    # Prologis: no basic count, a diluted one with OP units: the cover stands.
    assert shares(968.511e6, 932.338e6, "NULL", "1") == 932.338e6
    assert shares(240e6, 253016971, 240e6, "1") == 253016971          # buybacks: the cover
    assert shares(100e6, 50e6, 99e6, "1") == 100e6                    # partial: the diluted
    assert E._STALE_COVER in E._SH


def test_a_filer_with_no_share_count_has_no_market_value():
    """PDD, BIDU and BP were worth 0: the missing cover joined as 0 and stood."""
    chdb = pytest.importorskip("chdb")
    from metrics.engine import executors as E

    def shares(diluted, cover, basic):
        sql = E._value_shares(f"CAST({diluted} AS Nullable(Float64))", f"nullIf(toFloat64({cover}), 0)",
                              f"CAST({basic} AS Nullable(Float64))")
        return str(chdb.query(f"SELECT {sql}", "CSV")).strip()
    assert shares("NULL", 0, "NULL") == "\\N"
    assert shares(100, 0, "NULL") == "100" and shares("NULL", 0, 90) == "90"
    assert shares("NULL", 95, "NULL") == "95" and shares(120, 95, 100) == "95"


def test_a_comparative_filed_later_does_not_replace_a_newer_period() -> None:
    # Quantinuum: September 2026 on file 5 November, September 2025 first filed the 10th.
    sql = E.render("price_to_book")
    assert "max(period_end) OVER (PARTITION BY symbol ORDER BY filed" in sql
    assert "WHERE period_end = newest_period" in sql

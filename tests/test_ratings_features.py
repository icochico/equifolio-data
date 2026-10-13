from datetime import date, timedelta

import polars as pl
import pytest

from src.transform.ratings import features as F


def facts(rows):
    # (symbol, source, period_type, dt, metric, value, known)
    return pl.DataFrame(rows, schema={"symbol": pl.Utf8, "source": pl.Utf8, "period_type": pl.Utf8,
                                      "dt": pl.Date, "metric": pl.Utf8, "value": pl.Float64,
                                      "known": pl.Date}, orient="row")


def quarters(sym, metric, ends_values, lag=40):
    return [(sym, "fs", "quarterly", e, metric, v, e + timedelta(days=lag)) for e, v in ends_values]


Q = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31),
     date(2026, 3, 31), date(2026, 6, 30)]


def weekly(sym, start, n, px):
    return [(sym, start + timedelta(weeks=i), px(i), px(i)) for i in range(n)]


def store(rows, prices=(), sic=None, guidance=None, splits=(), actions=()):
    p = pl.DataFrame(list(prices), schema={"symbol": pl.Utf8, "wk": pl.Date, "adj": pl.Float64,
                                           "close": pl.Float64}, orient="row")
    g = guidance if guidance is not None else pl.DataFrame(schema=F.GUIDANCE_SCHEMA)
    return F.Store(facts=facts(rows), prices=p, sic=sic or {"X": "3571"}, guidance=g,
                   splits=pl.DataFrame(list(splits), schema=F.SPLITS_SCHEMA, orient="row"),
                   actions=pl.DataFrame(list(actions), schema=F.ACTIONS_SCHEMA, orient="row"))


def test_ttm_sums_four_known_quarters_and_respects_first_filed():
    rows = quarters("X", "revenue", zip(Q, [100, 110, 120, 130, 140, 150]))
    s = store(rows)
    # On 2026-07-15 the June quarter (known 2026-08-09) is not yet filed.
    f = F.features_at(s, date(2026, 7, 15), ratio_lag_days=75).row(0, named=True)
    assert f["rev_ttm"] == pytest.approx(110 + 120 + 130 + 140)
    assert f["period_end"] == "2026-03-31"


def test_ttm_falls_back_to_annual_when_quarters_are_missing():
    rows = [("X", "fs", "annual", date(2025, 12, 31), "revenue", 500.0, date(2026, 2, 20)),
            ("X", "fs", "annual", date(2024, 12, 31), "revenue", 400.0, date(2025, 2, 20))]
    f = F.features_at(store(rows), date(2026, 6, 30), ratio_lag_days=75).row(0, named=True)
    assert f["rev_ttm"] == 500.0
    assert f["rev_growth_ttm"] == pytest.approx(0.25)


def test_quarter_growth_and_acceleration():
    # Eight quarters: the year-ago TTM needs the four before June 2025.
    early = [date(2024, 9, 30), date(2024, 12, 31)]
    rows = quarters("X", "revenue", zip(early + Q, [100, 100, 100, 100, 100, 100, 150, 150]))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=75).row(0, named=True)
    assert f["rev_growth_q"] == pytest.approx(0.5)            # Jun 26 vs Jun 25
    assert f["rev_growth_ttm"] == pytest.approx(500 / 400 - 1)
    assert f["rev_accel"] == pytest.approx(0.5 - 0.25)


def test_ratio_metrics_wait_the_lag_and_are_scaled_to_fractions():
    rows = [("X", "mv", "quarterly", date(2026, 6, 30), "cash_conversion", 1.5, date(2026, 6, 30))]
    early = F.features_at(store(rows), date(2026, 8, 1), ratio_lag_days=75).row(0, named=True)
    late = F.features_at(store(rows), date(2026, 9, 15), ratio_lag_days=75).row(0, named=True)
    live = F.features_at(store(rows), date(2026, 8, 1), ratio_lag_days=0).row(0, named=True)
    assert early["cash_conversion"] is None
    assert late["cash_conversion"] == pytest.approx(1.5)
    assert live["cash_conversion"] == pytest.approx(1.5)


def _shares(sym, end, n):
    return [(sym, "fs", "quarterly", end, "shares_outstanding", n, end + timedelta(days=30))]


def test_market_cap_is_filed_shares_times_the_close():
    rows = _shares("X", date(2026, 6, 30), 1e8)
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0 if i == 0 else 12.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1.2e9)
    assert f["price"] == 12.0 and f["in_universe"] is True


def test_a_split_after_the_share_count_is_undone_by_the_fails_to_deliver_factor():
    # 1e8 shares filed for June 2020; a 4:1 split later. The vendor close is on
    # today's basis (25 for an actual 100), and fails-to-deliver priced it at 100.
    rows = _shares("X", date(2020, 6, 30), 1e8)
    px = weekly("X", date(2020, 6, 29), 14, lambda i: 25.0)
    splits = [("X", date(2020, 6, 29), 4.0), ("X", date(2020, 9, 28), 4.0)]
    f = F.features_at(store(rows, px, splits=splits), date(2020, 9, 28), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(25.0 * 1e8 * 4)
    assert f["price"] == pytest.approx(100.0)       # the price then, for the $1 floor and CHS log price


def test_corporate_actions_stand_in_where_fails_to_deliver_is_silent():
    rows = _shares("X", date(2020, 6, 30), 1e8)
    px = weekly("X", date(2020, 6, 29), 14, lambda i: 25.0)
    actions = [("X", date(2021, 7, 19), 4.0)]
    f = F.features_at(store(rows, px, actions=actions), date(2020, 9, 28), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(25.0 * 1e8 * 4)
    assert f["price"] == pytest.approx(100.0)


def test_a_factor_that_is_no_split_ratio_is_ignored():
    # A reused ticker: fails-to-deliver prices another company.
    rows = _shares("X", date(2020, 6, 30), 1e8)
    px = weekly("X", date(2020, 6, 29), 14, lambda i: 25.0)
    splits = [("X", date(2020, 6, 29), 7.3), ("X", date(2020, 9, 28), 7.3)]
    f = F.features_at(store(rows, px, splits=splits), date(2020, 9, 28), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(25.0 * 1e8)


def test_negative_equity_still_has_market_leverage():
    rows = (_shares("X", date(2026, 6, 30), 1e8)
            + [("X", "fs", "quarterly", date(2026, 6, 30), "total_liabilities", 3e9, date(2026, 7, 30)),
               ("X", "fs", "quarterly", date(2026, 6, 30), "stockholders_equity", -5e8, date(2026, 7, 30))])
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["tlmta"] == pytest.approx(0.75)
    assert f["book_to_market"] == pytest.approx(-0.5)


def test_runway_only_for_cash_burners():
    burn = quarters("X", "operating_cash_flow", zip(Q[2:], [-30, -30, -30, -30])) + [
        ("X", "fs", "quarterly", Q[-1], "cash_and_equivalents", 240.0, Q[-1] + timedelta(days=40))]
    f = F.features_at(store(burn), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["runway_months"] == pytest.approx(240 / (120 / 12))
    earn = quarters("X", "operating_cash_flow", zip(Q[2:], [30, 30, 30, 30]))
    g = F.features_at(store(earn), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert g["runway_months"] == 120.0


def test_excess_return_and_volatility_from_weekly_closes():
    px = weekly("X", date(2025, 6, 2), 60, lambda i: 10.0 * (1.01 ** i)) + \
         weekly("SPY", date(2025, 6, 2), 60, lambda i: 100.0)
    f = F.features_at(store([], px, sic={"X": "3571", "SPY": ""}), date(2026, 7, 20),
                      ratio_lag_days=0)
    x = f.filter(pl.col("symbol") == "X").row(0, named=True)
    assert x["exret_1y"] == pytest.approx(52 * 0.00995, rel=0.02)
    assert x["sigma_1y"] == pytest.approx(0.0, abs=1e-9)


def test_guided_growth_from_a_year_revenue_outlook():
    rows = [("X", "fs", "annual", date(2025, 12, 31), "revenue", 1000.0, date(2026, 2, 20))]
    g = pl.DataFrame([("X", date(2026, 5, 1), "revenue", "year", date(2026, 12, 31), "usd", 1100.0, 1300.0)],
                     schema=F.GUIDANCE_SCHEMA, orient="row")
    f = F.features_at(store(rows, guidance=g), date(2026, 6, 30), ratio_lag_days=0).row(0, named=True)
    assert f["guided_growth"] == pytest.approx(0.2)


def test_lenders_are_flagged():
    s = store([], sic={"X": "6022"})
    s.facts = facts([("X", "fs", "annual", date(2025, 12, 31), "revenue", 1.0, date(2026, 2, 1))])
    assert F.features_at(s, date(2026, 6, 30), ratio_lag_days=0)["is_lender"][0] is True


def _q4(sym, metric, v):
    return quarters(sym, metric, zip(Q[2:], [v] * 4))


def _point(sym, metric, v):
    return [(sym, "fs", "quarterly", Q[-1], metric, v, Q[-1] + timedelta(days=40))]


def test_roic_is_built_from_filed_facts_not_the_metric_engine():
    # findata's own roic is NaN for most filers (EBIT needs interest_expense);
    # the ratings compute it from the statements, falling back to operating income.
    rows = (_q4("X", "operating_income", 25.0) + _q4("X", "pretax_income", 20.0)
            + _q4("X", "income_tax_expense", 4.0)
            + _point("X", "debt_noncurrent", 300.0) + _point("X", "debt_current", 100.0)
            + _point("X", "stockholders_equity", 700.0) + _point("X", "cash_and_equivalents", 100.0))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    # EBIT falls back to operating income (no interest filed): 100; tax 16/80 = 20%; IC 1000
    assert f["roic"] == pytest.approx(0.08)
    assert f["roic_spread"] == pytest.approx(0.0)


def test_roic_uses_pretax_plus_interest_and_caps_the_tax_rate():
    rows = (_q4("X", "pretax_income", 20.0) + _q4("X", "interest_expense", 5.0)
            + _q4("X", "income_tax_expense", 10.0)
            + _point("X", "debt_total", 500.0) + _point("X", "stockholders_equity", 500.0))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    # EBIT 100, tax 40/80 = 50% capped at 35%, IC 1000
    assert f["roic"] == pytest.approx(0.065)


def test_roic_is_null_when_invested_capital_is_not_positive():
    rows = (_q4("X", "operating_income", 25.0) + _point("X", "stockholders_equity", -50.0))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["roic"] is None and f["roic_spread"] is None


def test_net_debt_to_ebitda_is_struck_on_ttm_ebitda():
    # findata's debt_to_ebitda divides by one quarter's EBITDA (4x too high).
    rows = (_q4("X", "operating_income", 20.0) + _q4("X", "depreciation_amortization", 5.0)
            + _q4("X", "interest_expense", 2.0) + _q4("X", "pretax_income", 18.0)
            + _point("X", "debt_total", 350.0) + _point("X", "cash_and_equivalents", 50.0))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["net_debt_ebitda"] == pytest.approx(300 / 100)
    assert f["interest_coverage"] == pytest.approx(80 / 8)


def test_net_debt_to_ebitda_is_null_when_ebitda_is_not_positive():
    rows = (_q4("X", "operating_income", -20.0) + _q4("X", "depreciation_amortization", 5.0)
            + _point("X", "debt_total", 350.0))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["net_debt_ebitda"] is None


def test_an_adr_share_count_is_put_on_the_depositary_basis():
    # Filed counts are ordinary shares; the price is per ADS (5 ordinary shares).
    rows = _shares("X", date(2026, 6, 30), 5e8)
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0)
    s = store(rows, px)
    s.adr = {"X": 5.0}
    f = F.features_at(s, date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1e9)


def _px_frame(rows):
    return pl.DataFrame(rows, schema={"symbol": pl.Utf8, "wk": pl.Date, "adj": pl.Float64, "close": pl.Float64},
                        orient="row")


def test_an_unadjusted_split_in_the_vendor_series_is_repaired():
    # A 2:1 split in September. The vendor re-wrote August onward on the new
    # basis but left July unadjusted, so the series falls 50% in a week it did not.
    wk = [date(2026, 7, 6) + timedelta(weeks=i) for i in range(8)]
    px = _px_frame([("X", w, 160.0 if w < date(2026, 8, 3) else 80.0,
                     160.0 if w < date(2026, 8, 3) else 80.0) for w in wk])
    # The re-write starts mid-week, so the jump week itself mixes both bases.
    splits = pl.DataFrame([("X", w, 1.0 if w < date(2026, 8, 3) else 1.5 if w == date(2026, 8, 3) else 2.0)
                           for w in wk], schema=F.SPLITS_SCHEMA, orient="row")
    p, sp = F.repair_prices(px, splits)
    assert p["adj"].to_list() == pytest.approx([80.0] * 8)
    assert p["close"].to_list() == pytest.approx([80.0] * 8)
    assert dict(zip(sp["wk"], sp["f"]))[date(2026, 7, 6)] == pytest.approx(2.0)


def test_a_real_collapse_is_not_repaired():
    # The unadjusted price fell too (fails-to-deliver factor unchanged): a crash.
    wk = [date(2026, 7, 6) + timedelta(weeks=i) for i in range(8)]
    px = _px_frame([("X", w, 10.0 if w < date(2026, 8, 3) else 5.0,
                     10.0 if w < date(2026, 8, 3) else 5.0) for w in wk])
    splits = pl.DataFrame([("X", w, 1.0) for w in wk], schema=F.SPLITS_SCHEMA, orient="row")
    p, _ = F.repair_prices(px, splits)
    assert p["adj"].to_list() == px["adj"].to_list()


def test_without_fails_to_deliver_nothing_is_repaired():
    wk = [date(2026, 7, 6) + timedelta(weeks=i) for i in range(8)]
    px = _px_frame([("X", w, 160.0 if w < date(2026, 8, 3) else 80.0,
                     160.0 if w < date(2026, 8, 3) else 80.0) for w in wk])
    p, _ = F.repair_prices(px, pl.DataFrame(schema=F.SPLITS_SCHEMA))
    assert p["adj"].to_list() == px["adj"].to_list()


def test_a_split_artifact_is_found_through_a_week_of_market_noise():
    # APH, Aug 2026: 160.70 -> 84.59 (0.526: a 2:1 basis change and a 5% fall).
    wk = [date(2026, 7, 20), date(2026, 7, 27), date(2026, 8, 3), date(2026, 8, 10)]
    px = _px_frame([("X", w, v, v) for w, v in zip(wk, [152.67, 160.70, 84.59, 83.56])])
    splits = pl.DataFrame([("X", w, f) for w, f in zip(wk, [1.0, 1.0, 2.0, 2.0])], schema=F.SPLITS_SCHEMA,
                          orient="row")
    p, _ = F.repair_prices(px, splits)
    assert p["adj"].to_list() == pytest.approx([76.335, 80.35, 84.59, 83.56])


def test_an_implausible_outstanding_count_yields_to_the_diluted_count():
    # IREN, June 2026: shares_outstanding filed as 2.
    rows = (_shares("X", date(2026, 6, 30), 2.0)
            + [("X", "fs", "quarterly", date(2026, 6, 30), "shares_diluted", 1e8, date(2026, 7, 30))])
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1e9)


def test_an_up_c_keeps_the_outstanding_count_of_every_class():
    # Blue Owl: diluted EPS counts Class A only; the cover counts every class.
    rows = (_shares("X", date(2026, 6, 30), 1.5e9)
            + [("X", "fs", "quarterly", date(2026, 6, 30), "shares_diluted", 6e8, date(2026, 7, 30))])
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1.5e10)


def test_roic_measures_invested_capital_from_the_operating_side():
    # FLNC: $400M of convertible notes under a tag the normaliser does not map,
    # so no debt is filed. Invested capital from the asset side does not need it:
    # assets 2348 - cash 387 - (current liabilities 1200 - current debt 0) = 761.
    rows = (_q4("X", "operating_income", -10.0) + _q4("X", "pretax_income", -10.0)
            + _point("X", "total_assets", 2348.0) + _point("X", "cash_and_equivalents", 387.0)
            + _point("X", "current_liabilities", 1200.0) + _point("X", "stockholders_equity", 458.0))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["roic"] == pytest.approx(-40.0 * (1 - 0.21) / 761.0)


def test_roic_falls_back_to_debt_plus_equity_without_current_liabilities():
    rows = (_q4("X", "operating_income", 25.0) + _point("X", "debt_total", 500.0)
            + _point("X", "stockholders_equity", 500.0))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["roic"] == pytest.approx(100 * 0.79 / 1000)


def test_interest_from_another_period_is_not_mixed_into_ebit():
    # Quarterly interest tags stop; the fiscal-year figure must not be paired
    # with four quarters of pretax income (FLNC: -80x coverage).
    rows = (_q4("X", "pretax_income", -10.0) + _q4("X", "operating_income", -8.0)
            + [("X", "fs", "annual", date(2025, 9, 30), "interest_expense", 0.5, date(2025, 11, 25))])
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["interest_coverage"] is None
    assert f["ebit"] == pytest.approx(-32.0)          # operating income, not pretax + a year's interest


def test_ebit_falls_back_to_pretax_income_when_nothing_else_is_filed():
    # FLNC files no operating income; pretax income understates EBIT by the
    # interest only.
    rows = (_q4("X", "pretax_income", -10.0)
            + [("X", "fs", "annual", date(2025, 9, 30), "interest_expense", 0.5, date(2025, 11, 25))])
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["ebit"] == pytest.approx(-40.0)


def test_a_one_off_gain_below_operating_income_stays_out_of_ebit():
    # TDC, March 2026: pretax income 437 on operating income -36 (a disposal gain).
    rows = (quarters("X", "operating_income", zip(Q[2:], [61.0, 54.0, -36.0, 48.0]))
            + quarters("X", "pretax_income", zip(Q[2:], [54.0, 53.0, 437.0, 47.0]))
            + quarters("X", "interest_expense", zip(Q[2:], [7.0, 6.0, 6.0, 6.0])))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["ebit"] == pytest.approx(127.0)
    assert f["interest_coverage"] == pytest.approx(127.0 / 25.0)


def _scg(sym, v):
    return [(sym, "mv", "quarterly", Q[-1], "share_count_growth", v, Q[-1])]


def test_a_share_count_fall_without_buybacks_is_not_believed():
    # FLNC: an Up-C's diluted count dropped its Class B units (184M -> 132M);
    # findata read a 25% buyback that no cash paid for. Also reverse splits it
    # has not adjusted (-99.9%).
    rows = _shares("X", Q[-1], 1e8) + _scg("X", -25.0) + _q4("X", "buybacks", 0.0)
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["dilution"] is None


def test_a_share_count_fall_paid_for_with_buybacks_stands():
    # $1B market cap, 10% fewer shares, $110M spent on buybacks.
    rows = _shares("X", Q[-1], 1e8) + _scg("X", -10.0) + _q4("X", "buybacks", -27.5e6)
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["dilution"] == pytest.approx(-0.10)


def test_small_share_count_changes_need_no_corroboration():
    rows = _shares("X", Q[-1], 1e8) + _scg("X", 3.0)
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["dilution"] == pytest.approx(0.03)


def test_ttm_growth_compares_twelve_months_with_the_twelve_before_at_a_quarter_end():
    # Between a quarter end and its 10-Q the year-ago TTM must end a year
    # before the current one, not a year before the date (review finding #1:
    # +2% a quarter read 6.1%, nine months of growth, on every quarter end).
    ends = [date(2024, 3, 31) + timedelta(days=91 * i) for i in range(10)]
    vals = [100 * 1.02 ** i for i in range(10)]
    rows = quarters("X", "revenue", zip(ends, vals), lag=40)
    as_of = ends[-1] + timedelta(days=10)          # the last quarter is not filed yet
    f = F.features_at(store(rows), as_of, ratio_lag_days=0).row(0, named=True)
    assert f["rev_growth_ttm"] == pytest.approx(1.02 ** 4 - 1, rel=1e-6)


def test_an_annual_filer_before_its_10k_compares_the_two_filed_years():
    rows = [("X", "fs", "annual", date(2024, 12, 31), "revenue", 500.0, date(2025, 2, 20)),
            ("X", "fs", "annual", date(2023, 12, 31), "revenue", 400.0, date(2024, 2, 20)),
            ("X", "fs", "annual", date(2025, 12, 31), "revenue", 600.0, date(2026, 2, 20))]
    f = F.features_at(store(rows), date(2026, 1, 15), ratio_lag_days=0).row(0, named=True)
    assert f["rev_growth_ttm"] == pytest.approx(0.25)   # FY24 over FY23, not FY24 over FY24


def test_a_burner_with_no_cash_filed_has_no_runway_not_zero():
    # Review: both cash tags missing read as 0 months of cash, a strong distress
    # signal and a false sentence on the card.
    burn = quarters("X", "operating_cash_flow", zip(Q[2:], [-30, -30, -30, -30]))
    f = F.features_at(store(burn), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["runway_months"] is None

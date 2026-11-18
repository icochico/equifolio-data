from datetime import date, timedelta

import polars as pl
import pytest

from src.transform.ratings import features as F
from src.transform.ratings import prices as P


def facts(rows):
    # (symbol, source, period_type, dt, metric, value, known)
    return pl.DataFrame(rows, schema={"symbol": pl.Utf8, "source": pl.Utf8, "period_type": pl.Utf8,
                                      "dt": pl.Date, "metric": pl.Utf8, "value": pl.Float64,
                                      "known": pl.Date}, orient="row")


def quarters(sym, metric, ends_values, lag=40):
    return [(sym, "fs", "quarterly", e, metric, v, e + timedelta(days=lag)) for e, v in ends_values]


Q = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31),
     date(2026, 3, 31), date(2026, 6, 30)]


def monthly(sym, first_month_end, n, px):
    """n resellable month-end closes from `first_month_end` (prices.MONTHLY_SCHEMA rows)."""
    out, d = [], first_month_end
    for i in range(n):
        out.append((sym, d, px(i), "ftd"))
        d = (d.replace(day=1) + timedelta(days=32)).replace(day=1) + timedelta(days=31)
        d = d.replace(day=1) - timedelta(days=1)
    return out


def store(rows, prices=(), sic=None, guidance=None, actions=()):
    m = pl.DataFrame(list(prices), schema=P.MONTHLY_SCHEMA, orient="row")
    g = guidance if guidance is not None else pl.DataFrame(schema=F.GUIDANCE_SCHEMA)
    return F.Store(facts=facts(rows), monthly=m, sic=sic or {"X": "3571"}, guidance=g,
                   actions=pl.DataFrame(list(actions), schema=F.ACTIONS_SCHEMA, orient="row"))


def test_ttm_sums_four_known_quarters_and_respects_first_filed():
    rows = quarters("X", "revenue", zip(Q, [100, 110, 120, 130, 140, 150]))
    s = store(rows)
    # On 2026-07-15 the June quarter (known 2026-08-09) is not yet filed.
    f = F.features_at(s, date(2026, 7, 15), ratio_lag_days=75).row(0, named=True)
    assert f["rev_ttm"] == pytest.approx(110 + 120 + 130 + 140)
    assert f["period_end"] == "2026-03-31"


def test_ttm_keeps_its_quarters_while_the_latest_is_four_months_old():
    # GRAIL on 4 November 2026: quarters to June 2026 filed, the September
    # 10-Q not yet. The 400-day lookback cut September 2025 off that day, left
    # three quarters and fell back to fiscal 2025, beside a quarter growth
    # still read from June: the growth and health factors mixed periods.
    ends = [date(2024, 9, 30), date(2024, 12, 31)] + Q
    rev = [30.0, 38.3, 31.8, 35.5, 36.2, 43.6, 40.8, 44.7]
    rows = quarters("X", "revenue", zip(ends, rev))
    rows += [("X", "fs", "annual", date(2025, 12, 31), "revenue", 147.2, date(2026, 3, 12)),
             ("X", "fs", "annual", date(2024, 12, 31), "revenue", 125.6, date(2025, 3, 12))]
    f = F.features_at(store(rows), date(2026, 11, 4), ratio_lag_days=75).row(0, named=True)
    assert f["period_end"] == "2026-06-30"
    assert f["rev_ttm"] == pytest.approx(36.2 + 43.6 + 40.8 + 44.7)
    assert f["rev_growth_ttm"] == pytest.approx((36.2 + 43.6 + 40.8 + 44.7) / (38.3 + 31.8 + 35.5 + 30.0) - 1)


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


def test_forensic_scores_are_features_after_the_lag():
    rows = [("X", "mv", "quarterly", date(2026, 6, 30), "beneish_m_score", -1.2, date(2026, 6, 30)),
            ("X", "mv", "quarterly", date(2026, 6, 30), "altman_z_double_prime", 0.8, date(2026, 6, 30))]
    late = F.features_at(store(rows), date(2026, 9, 15), ratio_lag_days=75).row(0, named=True)
    assert late["beneish"] == pytest.approx(-1.2)
    assert late["altman_zpp"] == pytest.approx(0.8)


def _shares(sym, end, n):
    return [(sym, "fs", "quarterly", end, "shares_outstanding", n, end + timedelta(days=30))]


def test_market_cap_is_filed_shares_times_the_resellable_close():
    rows = _shares("X", date(2026, 6, 30), 1e8)
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0 if i == 0 else 12.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1.2e9)
    assert f["price"] == 12.0 and f["price_source"] == "ftd"


def test_a_split_after_the_share_count_is_put_on_the_prices_basis():
    # 1e8 shares filed for June 2020; a 4:1 split in August, which corporate
    # actions record. The resellable price is as traded (25 after the split).
    rows = _shares("X", date(2020, 6, 30), 1e8)
    px = monthly("X", date(2020, 6, 30), 3, lambda i: 100.0 if i < 2 else 25.0)
    actions = [("X", date(2020, 8, 15), 4.0)]
    f = F.features_at(store(rows, px, actions=actions), date(2020, 9, 10), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(25.0 * 4e8)
    assert f["price"] == pytest.approx(25.0)


def test_the_universe_is_set_by_filed_assets_with_a_price_floor_where_one_exists():
    big = [("X", "fs", "quarterly", Q[-1], "total_assets", 2e8, Q[-1] + timedelta(days=40))]
    no_price = F.features_at(store(big), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    penny = F.features_at(store(big, monthly("X", date(2026, 7, 31), 2, lambda i: 0.5)), date(2026, 9, 1),
                          ratio_lag_days=0).row(0, named=True)
    assert no_price["in_universe"] is True and penny["in_universe"] is False


def test_negative_equity_still_has_market_leverage():
    rows = (_shares("X", date(2026, 6, 30), 1e8)
            + [("X", "fs", "quarterly", date(2026, 6, 30), "total_liabilities", 3e9, date(2026, 7, 30)),
               ("X", "fs", "quarterly", date(2026, 6, 30), "stockholders_equity", -5e8, date(2026, 7, 30))])
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["tlmta"] == pytest.approx(0.75)
    assert f["book_to_market"] == pytest.approx(-0.5)


def test_cash_to_market_assets_counts_short_term_investments():
    """Astera Labs holds most of its liquidity as marketable securities."""
    bal = lambda m, v: ("X", "fs", "quarterly", date(2026, 6, 30), m, v, date(2026, 7, 30))
    rows = _shares("X", date(2026, 6, 30), 1e8) + [bal("total_liabilities", 0.0),
                                                    bal("cash_and_equivalents", 1e8), bal("short_term_investments", 4e8)]
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["cashmta"] == pytest.approx(5e8 / 1e9)


def test_runway_only_for_cash_burners():
    burn = quarters("X", "operating_cash_flow", zip(Q[2:], [-30, -30, -30, -30])) + [
        ("X", "fs", "quarterly", Q[-1], "cash_and_equivalents", 240.0, Q[-1] + timedelta(days=40))]
    f = F.features_at(store(burn), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["runway_months"] == pytest.approx(240 / (120 / 12))
    earn = quarters("X", "operating_cash_flow", zip(Q[2:], [30, 30, 30, 30]))
    g = F.features_at(store(earn), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert g["runway_months"] == 120.0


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
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
    s = store(rows, px)
    s.adr = {"X": 5.0}
    f = F.features_at(s, date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1e9)


def test_an_implausible_outstanding_count_yields_to_the_diluted_count():
    # IREN, June 2026: shares_outstanding filed as 2.
    rows = (_shares("X", date(2026, 6, 30), 2.0)
            + [("X", "fs", "quarterly", date(2026, 6, 30), "shares_diluted", 1e8, date(2026, 7, 30))])
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1e9)


def test_an_up_c_keeps_the_outstanding_count_of_every_class():
    # Blue Owl: diluted EPS counts Class A only; the cover counts every class.
    rows = (_shares("X", date(2026, 6, 30), 1.5e9)
            + [("X", "fs", "quarterly", date(2026, 6, 30), "shares_diluted", 6e8, date(2026, 7, 30))])
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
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
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["dilution"] is None


def test_a_share_count_fall_paid_for_with_buybacks_stands():
    # $1B market cap, 10% fewer shares, $110M spent on buybacks.
    rows = _shares("X", Q[-1], 1e8) + _scg("X", -10.0) + _q4("X", "buybacks", -27.5e6)
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["dilution"] == pytest.approx(-0.10)


def test_small_share_count_changes_need_no_corroboration():
    rows = _shares("X", Q[-1], 1e8) + _scg("X", 3.0)
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 10.0)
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


def test_return_and_volatility_come_from_the_monthly_series():
    rows = _shares("X", date(2026, 6, 30), 1e8)
    px = (monthly("X", date(2025, 8, 31), 13, lambda i: 10.0 * 1.02 ** i)
          + monthly("Y", date(2025, 8, 31), 13, lambda i: 10.0))
    f = F.features_at(store(rows, px, sic={"X": "3571", "Y": "3571"}), date(2026, 9, 1), ratio_lag_days=0)
    x = f.filter(pl.col("symbol") == "X").row(0, named=True)
    assert x["exret_1y"] > 0 and x["sigma_1y"] == pytest.approx(0.0, abs=1e-9)


def test_market_cap_uses_the_close_before_a_pending_split():
    rows = _shares("X", date(2026, 6, 30), 1e8)
    px = monthly("X", date(2026, 6, 30), 3, lambda i: 160.0 if i < 2 else 82.0)   # Jul 160, Aug 82
    f = F.features_at(store(rows, px), date(2026, 9, 10), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(160.0 * 1e8)


def _guide(sym, filed, period_end, lo, hi):
    return (sym, filed, "revenue", "year", period_end, "usd", lo, hi)


def test_guidance_reads_the_latest_filing_for_the_period():
    # FLNC: $3.4B guided first, cut to $3.0B in August and $2.4B in September.
    rows = [("X", "fs", "annual", date(2025, 9, 30), "revenue", 2.263e9, date(2025, 11, 25))]
    g = pl.DataFrame([_guide("X", date(2025, 11, 25), date(2026, 9, 30), 3.2e9, 3.6e9),
                      _guide("X", date(2026, 8, 5), date(2026, 9, 30), 3.0e9, 3.0e9),
                      _guide("X", date(2026, 9, 16), date(2026, 9, 30), 2.4e9, 2.4e9)],
                     schema=F.GUIDANCE_SCHEMA, orient="row")
    f = F.features_at(store(rows, guidance=g), date(2026, 9, 20), ratio_lag_days=0).row(0, named=True)
    assert f["guided_growth"] == pytest.approx(2.4 / 2.263 - 1, rel=1e-6)


def test_guidance_for_a_year_that_has_ended_is_not_forward_growth():
    rows = [("X", "fs", "annual", date(2025, 9, 30), "revenue", 2.263e9, date(2025, 11, 25))]
    g = pl.DataFrame([_guide("X", date(2026, 9, 16), date(2026, 9, 30), 2.4e9, 2.4e9)],
                     schema=F.GUIDANCE_SCHEMA, orient="row")
    f = F.features_at(store(rows, guidance=g), date(2026, 10, 13), ratio_lag_days=0).row(0, named=True)
    assert f["guided_growth"] is None


def test_gross_margin_is_trailing_twelve_months():
    # FLNC: 5.1% in the latest quarter, 9.3% over the year (the fair value moved to TTM too).
    rows = (quarters("X", "revenue", zip(Q[2:], [100.0] * 4)) + quarters("X", "gross_profit", zip(Q[2:], [15.0, 12.0, 10.0, 5.0])))
    f = F.features_at(store(rows), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["gross_margin"] == pytest.approx(42.0 / 400.0)


def test_an_insurers_inputs_come_from_its_premiums_and_claims():
    # LMND, roughly: premiums +32% while revenue +65%, a 60% loss ratio.
    ins = {"X": "6331"}
    rows = (quarters("X", "premiums_written_gross", zip(Q, [100.0, 110.0, 120.0, 130.0, 132.0, 145.2]))
            + quarters("X", "premiums_earned_net", zip(Q[2:], [60.0, 70.0, 80.0, 90.0]))
            + quarters("X", "premiums_written_net", zip(Q[2:], [70.0, 75.0, 80.0, 85.0]))
            + quarters("X", "claims_incurred_net", zip(Q[2:], [36.0, 42.0, 48.0, 54.0]))
            + quarters("X", "net_income", zip(Q[2:], [-5.0] * 4))
            + _point("X", "stockholders_equity", 500.0) + _point("X", "claims_reserves", 300.0)
            + _point("X", "investments", 780.0) + _point("X", "cash_and_equivalents", 370.0))
    early = [date(2024, 9, 30), date(2024, 12, 31)]
    rows += quarters("X", "premiums_written_gross", zip(early, [90.0, 95.0]))
    f = F.features_at(store(rows, sic=ins), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["is_insurer"] is True
    assert f["loss_ratio"] == pytest.approx(180.0 / 300.0)
    assert f["premium_growth"] == pytest.approx((120 + 130 + 132 + 145.2) / (90 + 95 + 100 + 110) - 1)
    assert f["premium_leverage"] == pytest.approx(310.0 / 500.0)
    assert f["reserves_to_equity"] == pytest.approx(0.6)
    assert f["liquidity_to_reserves"] == pytest.approx((780.0 + 370.0) / 300.0)
    assert f["roe"] == pytest.approx(-20.0 / 500.0)


def test_an_insurers_loss_ratio_change_over_the_year():
    ends = [date(2024, 9, 30), date(2024, 12, 31)] + Q
    rows = (quarters("X", "premiums_earned_net", zip(ends, [100.0] * 8))
            + quarters("X", "claims_incurred_net", zip(ends, [70.0] * 4 + [60.0] * 4)))
    f = F.features_at(store(rows, sic={"X": "6331"}), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["loss_ratio"] == pytest.approx(0.60)
    assert f["loss_ratio_change"] == pytest.approx(-0.10)


def test_an_insurers_growth_inputs_are_its_premiums_not_its_revenue():
    ends = [date(2024, 9, 30), date(2024, 12, 31)] + Q
    rows = (quarters("X", "revenue", zip(ends, [100, 100, 100, 100, 100, 100, 150, 200]))   # reinsurance step-up
            + quarters("X", "premiums_written_gross", zip(ends, [100, 100, 100, 100, 110, 110, 125, 130])))
    g = pl.DataFrame([_guide("X", date(2026, 7, 29), date(2026, 12, 31), 900.0, 900.0)], schema=F.GUIDANCE_SCHEMA, orient="row")
    f = F.features_at(store(rows, sic={"X": "6331"}, guidance=g), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["rev_growth_ttm"] == pytest.approx(f["premium_growth"])
    assert f["rev_growth_q"] == pytest.approx(130 / 100 - 1)          # Jun 26 premium vs Jun 25
    assert f["guided_growth"] is None                                   # revenue guidance, the wrong line for an insurer


def test_a_life_insurers_benefits_are_not_a_loss_ratio():
    # Life and health carriers pay out most of their premium by design (UNH ~85%):
    # the property-casualty loss ratio would read them as failing.
    rows = (quarters("X", "premiums_earned_net", zip(Q[2:], [100.0] * 4))
            + quarters("X", "claims_incurred_net", zip(Q[2:], [88.0] * 4)))
    f = F.features_at(store(rows, sic={"X": "6311"}), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["loss_ratio"] is None and f["loss_ratio_change"] is None


def test_a_loss_ratio_never_divides_a_years_claims_by_another_twelve_months():
    # LMND files claims only annually ($347M, FY25) and premiums quarterly: claims
    # over TTM premiums read 44%; on the same fiscal year it is 66%.
    rows = (quarters("X", "premiums_earned_net", zip(Q[2:], [190.0, 200.0, 210.0, 220.0]))
            + [("X", "fs", "annual", date(2025, 12, 31), "premiums_earned_net", 526.0, date(2026, 2, 25)),
               ("X", "fs", "annual", date(2025, 12, 31), "claims_incurred_net", 347.0, date(2026, 2, 25))])
    f = F.features_at(store(rows, sic={"X": "6331"}), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["loss_ratio"] == pytest.approx(347.0 / 526.0)


def test_an_insurer_with_only_annual_premiums_takes_its_quarter_from_revenue():
    # Allstate tags no quarterly premium line companyfacts carries (12 of 145
    # insurers): with no quarter at all its Growth went unrated on coverage.
    ends = [date(2024, 9, 30), date(2024, 12, 31)] + Q
    rows = (quarters("X", "revenue", zip(ends, [100, 100, 100, 100, 100, 100, 110, 120]))
            + [("X", "fs", "annual", date(2024, 12, 31), "premiums_earned_net", 400.0, date(2025, 2, 20)),
               ("X", "fs", "annual", date(2025, 12, 31), "premiums_earned_net", 440.0, date(2026, 2, 20))])
    f = F.features_at(store(rows, sic={"X": "6331"}), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert f["rev_growth_q"] == pytest.approx(120 / 100 - 1)


def test_a_life_insurers_reserves_are_not_read_from_its_claims_line():
    # AFL: its liabilities are policy reserves, not claims reserves, so claims
    # reserves of 1.7% of equity scored it top marks on two Health inputs.
    rows = (quarters("X", "premiums_earned_net", zip(Q[2:], [100.0] * 4))
            + quarters("X", "claims_reserves", zip(Q[2:], [10.0] * 4))
            + quarters("X", "investments", zip(Q[2:], [5000.0] * 4))
            + quarters("X", "stockholders_equity", zip(Q[2:], [600.0] * 4)))
    life = F.features_at(store(rows, sic={"X": "6311"}), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert life["reserves_to_equity"] is None and life["liquidity_to_reserves"] is None
    pc = F.features_at(store(rows, sic={"X": "6331"}), date(2026, 9, 1), ratio_lag_days=0).row(0, named=True)
    assert pc["reserves_to_equity"] == pytest.approx(10 / 600)


def test_features_carry_momentum_inputs():
    px = monthly("X", date(2025, 6, 30), 14, lambda i: 10.0 * 1.03 ** i * (1.02 if i % 2 else 1.0))
    px += monthly("Y", date(2025, 6, 30), 14, lambda i: 10.0 * 0.99 ** i * (1.02 if i % 2 else 1.0))
    f = {r["symbol"]: r for r in F.features_at(store([], px), date(2026, 8, 15), ratio_lag_days=0)
         .iter_rows(named=True)}
    assert f["X"]["ret6_risk_adj"] > 0 > f["Y"]["ret6_risk_adj"]
    assert f["X"]["sigma_12m"] > 0

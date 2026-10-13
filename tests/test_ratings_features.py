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


def store(rows, prices=(), sic=None, guidance=None):
    p = pl.DataFrame(list(prices), schema={"symbol": pl.Utf8, "wk": pl.Date, "adj": pl.Float64,
                                           "close": pl.Float64}, orient="row")
    g = guidance if guidance is not None else pl.DataFrame(schema=F.GUIDANCE_SCHEMA)
    return F.Store(facts=facts(rows), prices=p, sic=sic or {"X": "3571"}, guidance=g)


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


def test_market_cap_is_carried_from_the_mark_by_the_price_move():
    rows = [("X", "mark", "quarterly", date(2026, 6, 29), "market_cap", 1e9, date(2026, 6, 29))]
    px = weekly("X", date(2026, 6, 29), 12, lambda i: 10.0 if i == 0 else 12.0)
    f = F.features_at(store(rows, px), date(2026, 9, 14), ratio_lag_days=0).row(0, named=True)
    assert f["mcap"] == pytest.approx(1.2e9)
    assert f["price"] == 12.0 and f["in_universe"] is True


def test_negative_equity_still_has_market_leverage():
    rows = [("X", "mark", "quarterly", date(2026, 6, 29), "market_cap", 1e9, date(2026, 6, 29)),
            ("X", "fs", "quarterly", date(2026, 6, 30), "total_liabilities", 3e9, date(2026, 7, 30)),
            ("X", "fs", "quarterly", date(2026, 6, 30), "stockholders_equity", -5e8, date(2026, 7, 30))]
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

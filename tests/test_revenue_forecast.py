"""Forward revenue growth from filed guidance, else findata's own forecast."""
import pytest

from src.transform import revenue_forecast as F


def test_the_forecast_fades_trailing_growth_halfway_to_the_industry():
    assert F.forecast_growth(0.60, 0.10, lo=-0.3, hi=1.0) == pytest.approx(0.35)


def test_extremes_are_held_to_the_industry_percentiles_first():
    # 400% trailing growth is winsorised to the 95th percentile (1.0) before the fade.
    assert F.forecast_growth(4.0, 0.10, lo=-0.3, hi=1.0) == pytest.approx(0.55)


def test_no_trailing_growth_no_forecast():
    assert F.forecast_growth(None, 0.10, lo=-0.3, hi=1.0) is None


def test_a_guided_year_ending_soon_is_not_the_whole_next_twelve_months():
    # FY guided at 1,000 with 800 already filed and 2 months left; after the
    # year ends, 10 months at 20% growth on the guided year's run-rate.
    ntm = F.ntm_from_guidance(ttm_revenue=900.0, guided_fy_mid=1000.0, filed_ytd=800.0,
                              months_left_in_fy=2, growth_after=0.20)
    assert ntm == pytest.approx(200.0 + 1000.0 * 1.20 * 10 / 12)


def test_guidance_wins_over_the_forecast_and_says_so():
    g = {"fy_mid": 1200.0, "filed_ytd": 300.0, "months_left": 9}
    growth, src = F.forward_growth(1000.0, g, trailing=0.05, industry_median=0.05, lo=-0.3, hi=1.0)
    assert src == "guidance"
    assert growth == pytest.approx((900.0 + 1200.0 * 1.05 * 3 / 12) / 1000.0 - 1)


def test_without_guidance_the_forecast_is_used():
    growth, src = F.forward_growth(1000.0, None, trailing=0.30, industry_median=0.10, lo=-0.3, hi=1.0)
    assert (growth, src) == (pytest.approx(0.20), "forecast")


def test_no_revenue_no_forward_growth():
    assert F.forward_growth(0.0, None, trailing=0.3, industry_median=0.1, lo=-0.3, hi=1.0) == (None, None)


def test_the_guided_year_is_counted_from_the_last_filed_quarter_not_today():
    # Lemonade, read on 14 Oct 2026: Q2 is the last filed quarter, so the
    # guided year's unfiled remainder covers Q3 and Q4 — six months, not three.
    from datetime import date
    assert F.months_left(date(2026, 12, 31), ttm_end=date(2026, 6, 30)) == 6
    assert F.months_left(date(2027, 3, 31), ttm_end=date(2026, 6, 30)) == 9


def test_the_snapshot_uses_the_forecast_not_guidance_by_default():
    # Backtest 2026-10-14: guidance in place of the forecast moved the IC
    # 0.0388 -> 0.0375, and an earlier test found guided growth predicted
    # returns the wrong way. What a company guides is already in its price.
    import inspect
    assert inspect.signature(F.load).parameters["use_guidance"].default is False

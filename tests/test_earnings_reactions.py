"""The price move after an earnings report: base close, horizons, gaps and splits."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.transform import earnings_reactions as er


def weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


CAL = weekdays(date(2026, 8, 3), 40)  # Mon 3 Aug 2026 onwards
SPY = [(d, 100.0) for d in CAL]


def rel(day: date, session: str = "amc") -> dict:
    return {"period_end": date(2026, 7, 26), "fiscal_period": "Q", "release_date": day,
            "session": session, "form": "8-K"}


def flat(px: float = 50.0, cal: list[date] = CAL) -> list[tuple[date, float]]:
    return [(d, px) for d in cal]


WED = date(2026, 8, 12)


def test_amc_base_is_release_day_close():
    assert er.base_date(WED, "amc", CAL) == WED


def test_bmo_and_dmh_base_is_prior_close():
    assert er.base_date(WED, "bmo", CAL) == date(2026, 8, 11)
    assert er.base_date(WED, "dmh", CAL) == date(2026, 8, 11)


def test_weekend_amc_release_uses_last_close_before():
    assert er.base_date(date(2026, 8, 15), "amc", CAL) == date(2026, 8, 14)


def test_nvda_regression():
    base = 209.77
    i = CAL.index(WED)
    closes = [(d, base) for d in CAL[: i + 1]]
    after = {1: 0.088, 5: 0.083, 21: 0.058}
    for k, d in enumerate(CAL[i + 1:], start=1):
        r = after.get(k, after[1] if k < 5 else after[5] if k < 21 else after[21])
        closes.append((d, base * (1 + r)))
    out = er.measure(rel(WED), closes, SPY, [])
    assert out["base_date"] == WED and out["base_close"] == base
    assert out["moves"] == {"1": 0.088, "5": 0.083, "21": 0.058}
    assert out["spy"] == {"1": 0.0, "5": 0.0, "21": 0.0}
    assert out["note"] is None and out["split_factor"] == 1.0


def test_missing_bar_filled_within_three_days():
    i = CAL.index(WED)
    gap = {CAL[i + 3], CAL[i + 4], CAL[i + 5]}  # day 5 falls back to day 2
    closes = [(d, 50.0 if d <= WED else 55.0) for d in CAL if d not in gap]
    assert er.measure(rel(WED), closes, SPY, [])["moves"]["5"] == 0.1


def test_missing_bar_older_than_three_days_is_null():
    i = CAL.index(WED)
    gap = {CAL[i + k] for k in range(2, 6)}  # days 2-5 missing: day 1 is four back
    closes = [(d, 50.0 if d <= WED else 55.0) for d in CAL if d not in gap]
    out = er.measure(rel(WED), closes, SPY, [])
    assert out["moves"]["1"] == 0.1 and out["moves"]["5"] is None


def _split_closes(day_k: int, ratio: float, after_move: float = 0.0):
    """Flat at 100 through the base; from day `day_k` on, the as-traded price
    after a `ratio`-for-1 split (and an underlying move)."""
    i = CAL.index(WED)
    out = []
    for k, d in enumerate(CAL):
        if k <= i:
            out.append((d, 100.0))
        elif k - i < day_k:
            out.append((d, 100.0 * (1 + after_move)))
        else:
            out.append((d, 100.0 * (1 + after_move) / ratio))
    return out


def test_recorded_forward_split_is_adjusted():
    split_day = CAL[CAL.index(WED) + 3]
    out = er.measure(rel(WED), _split_closes(3, 2.0, 0.04), SPY, [(split_day, 2.0)])
    assert out["moves"]["5"] == pytest.approx(0.04) and out["moves"]["1"] == pytest.approx(0.04)
    assert out["split_factor"] == 2.0 and out["note"] is None


def test_split_recorded_weeks_late_still_adjusts():
    late = CAL[CAL.index(WED) + 3] + timedelta(days=20)
    out = er.measure(rel(WED), _split_closes(3, 2.0, 0.04), SPY, [(late, 2.0)])
    assert out["moves"]["21"] == pytest.approx(0.04)


def test_unrecorded_reverse_split_nulls_from_jump_on():
    out = er.measure(rel(WED), _split_closes(3, 0.05, 0.02), SPY, [])
    assert out["moves"]["1"] == pytest.approx(0.02)
    assert out["moves"]["5"] is None and out["moves"]["21"] is None
    assert out["note"] == "split"


def test_horizon_past_latest_bar_is_null():
    day = CAL[-4]
    out = er.measure(rel(day), flat(), SPY, [])
    assert out["moves"]["1"] == 0.0
    assert out["moves"]["5"] is None and out["moves"]["21"] is None
    assert out["note"] is None


def test_release_before_first_bar_is_no_price():
    out = er.measure(rel(date(2025, 5, 1)), flat(), SPY, [])
    assert out["base_close"] is None and out["note"] == "no_price"
    assert out["moves"] == {"1": None, "5": None, "21": None}


def test_average_ignores_nulls_and_needs_two():
    def r(v, s=0.01):
        return {"moves": {"1": v, "5": v, "21": v}, "spy": {"1": s, "5": s, "21": s}}
    avg = er.average([r(0.1), r(None), r(-0.05)])
    assert avg["5"] == {"mean": 0.025, "n": 2, "up": 1, "spy": 0.01}
    assert er.average([r(0.1)])["5"] is None


def test_split_jump_snaps():
    assert er.split_jump(100, 50) == 2.0
    assert er.split_jump(5, 100) == 0.05
    assert er.split_jump(100, 94) is None


def test_a_holiday_does_not_count_as_a_gap():
    i = CAL.index(WED)
    cal = [d for d in CAL if d != CAL[i + 2]]  # one weekday shut: a holiday
    spy = [(d, 100.0) for d in cal]
    out = er.measure(rel(WED), flat(cal=cal), spy, [])
    assert out["moves"]["5"] == 0.0 and out["note"] is None


def test_days_missing_from_iex_null_the_horizons_they_stretch():
    i = CAL.index(WED)
    cal = [d for d in CAL if not (CAL[i + 2] <= d <= CAL[i + 6])]  # a week not yet loaded
    spy = [(d, 100.0) for d in cal]
    out = er.measure(rel(WED), flat(cal=cal), spy, [])
    assert out["moves"]["1"] == 0.0
    assert out["moves"]["5"] is None and out["moves"]["21"] is None
    assert out["spy"]["5"] is None and out["note"] == "gap"


def test_recorded_split_with_an_ex_day_move_is_adjusted():
    # 2-for-1, and the shares rose 4% on the ex-day: 104 -> 54.08, a 1.92x jump.
    split_day = CAL[CAL.index(WED) + 3]
    i = CAL.index(WED)
    closes = [(d, 100.0 if k <= i + 2 else 54.08) for k, d in enumerate(CAL)]
    out = er.measure(rel(WED), closes, SPY, [(split_day, 2.0)])
    assert out["moves"]["5"] == pytest.approx(0.0816, abs=1e-4)
    assert out["split_factor"] == 2.0 and out["note"] is None


def test_unrecorded_reverse_split_with_an_ex_day_fall_is_not_a_gain():
    # 1-for-5, down 10% on the ex-day: 10 -> 45, a 4.5x jump no filing records yet.
    i = CAL.index(WED)
    closes = [(d, 10.0 if k <= i + 2 else 45.0) for k, d in enumerate(CAL)]
    out = er.measure(rel(WED), closes, SPY, [])
    assert out["moves"]["1"] == 0.0
    assert out["moves"]["5"] is None and out["moves"]["21"] is None
    assert out["note"] == "split"


def test_6k_filing_dates_the_newest_quarter_it_reports():
    # NBIS: each 6-K repeats a year-old quarter for comparison; only the newest
    # period in a filing was released that day.
    rows = [(date(2026, 6, 30), "Q2", date(2026, 8, 12)),
            (date(2026, 3, 31), "Q1", date(2026, 5, 13)),
            (date(2025, 12, 31), "Q4", date(2026, 2, 12)),
            (date(2025, 3, 31), "Q1", date(2026, 5, 13)),
            (date(2024, 12, 31), "Q4", date(2026, 2, 12))]
    got = er.six_k_releases(rows)
    assert [r["period_end"] for r in got] == [date(2026, 6, 30), date(2026, 3, 31),
                                              date(2025, 12, 31)]
    assert got[0] == {"period_end": date(2026, 6, 30), "fiscal_period": "Q",
                      "release_date": date(2026, 8, 12), "session": "bmo", "form": "6-K"}
    assert got[2]["fiscal_period"] == "FY"


def test_6k_filed_long_after_its_quarter_is_not_a_release():
    # A 6-K whose only quarter is more than four months old is a late
    # comparative or restatement, not the day the results came out.
    rows = [(date(2025, 3, 31), "Q1", date(2025, 9, 2))]
    assert er.six_k_releases(rows) == []


def test_filed_releases_win_over_6k_dates_for_the_same_quarter():
    filed = [{"period_end": date(2026, 6, 28), "fiscal_period": "Q",
              "release_date": date(2026, 8, 5), "session": "amc", "form": "8-K"}]
    six_k = er.six_k_releases([(date(2026, 6, 30), "Q2", date(2026, 8, 12)),
                               (date(2026, 3, 31), "Q1", date(2026, 5, 13))])
    got = er.merge_releases(filed, six_k, limit=4)
    assert [(r["period_end"], r["form"]) for r in got] == [(date(2026, 6, 28), "8-K"),
                                                         (date(2026, 3, 31), "6-K")]
    assert len(er.merge_releases(filed, six_k, limit=1)) == 1


def sessions(start: date, end: date) -> list[date]:
    from src.transform.market_calendar import is_session
    return [start + timedelta(days=k) for k in range((end - start).days + 1)
            if is_session(start + timedelta(days=k))]


def test_a_december_release_spans_three_holidays_and_is_no_gap():
    # Micron, 17 Dec 2025 after the close: 21 sessions on is 20 January, past
    # Christmas, New Year and Martin Luther King Day. It was marked a gap.
    cal = sessions(date(2025, 12, 1), date(2026, 2, 13))
    spy = [(d, 100.0) for d in cal]
    closes = [(d, 225.66 if d <= date(2025, 12, 17) else 365.575) for d in cal]
    out = er.measure({**rel(date(2025, 12, 17)), "period_end": date(2025, 11, 27)}, closes, spy, [])
    assert out["note"] is None
    assert out["moves"]["21"] == 0.62


def test_two_missing_sessions_in_a_month_are_still_a_gap():
    cal = sessions(date(2026, 8, 3), date(2026, 10, 30))
    i = cal.index(WED)
    missing = {cal[i + 7], cal[i + 8]}
    thin = [d for d in cal if d not in missing]
    out = er.measure(rel(WED), flat(cal=thin), [(d, 100.0) for d in thin], [])
    assert out["moves"]["21"] is None and out["note"] == "gap"

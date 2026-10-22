"""Market Fear & Greed: six market signals, each scored against its own three years."""
from __future__ import annotations

import pytest

from src.transform import market_fear_greed as M


def _rows(n, **over):
    return [{"dt": f"d{i:04d}", "momentum_125d": i / n, "strength_52w": 0.1, "breadth_200d": 0.5,
             "vix_vs_50d": -i / n, "put_call_oi": None, "safe_haven_20d": 0.0, **over}
            for i in range(n)]


_BARS = {"^GSPC": [100.0] * 124, "^VIX": [20.0] * 49, "SPY": [100.0] * 20, "IEF": [100.0] * 20}


def test_a_steady_rally_reads_greed_and_names_the_missing_options_signal():
    out = M.score_rows(_rows(800), start="d0799")
    assert len(out) == 1 and out[0]["score"] >= 56 and out[0]["label"] in ("Greed", "Extreme Greed")
    assert out[0]["confidence"] == 83.3 and out[0]["put_call_oi_score"] is None
    assert "Put/call open interest" in out[0]["missing"][0]


def test_fewer_than_252_sessions_of_history_scores_nothing():
    out = M.score_rows(_rows(200), start="d0199")[0]
    assert out["score"] is None and out["label"] == "Unavailable" and out["confidence"] == 0.0


def test_only_the_trailing_756_sessions_count():
    rows = _rows(1000)
    for r in rows[:243]:   # older than the 756 sessions before d0999: must not count
        r["momentum_125d"] = 99.0
    assert M.score_rows(rows, start="d0999")[0]["momentum_125d_score"] == 100.0
    rows[243]["momentum_125d"] = 99.0   # the oldest session inside the window does count
    assert M.score_rows(rows, start="d0999")[0]["momentum_125d_score"] < 100.0


def test_a_missing_vix_print_drops_the_signal_not_the_score():
    """Yesterday's VIX must not stand in for today's: the signal is missing."""
    rows = _rows(800)
    rows[-1]["vix_vs_50d"] = None
    out = M.score_rows(rows, start="d0799")[0]
    assert out["score"] is not None and out["vix_vs_50d_score"] is None
    assert out["vix_vs_50d"] is None and out["confidence"] == 66.7


def test_a_fear_signal_is_inverted():
    out = M.score_rows(_rows(800), start="d0799")[0]
    # VIX vs its average at its lowest in three years is calm: greed, not fear
    assert out["vix_vs_50d_score"] == 100.0


def test_live_levels_stand_in_for_todays_close():
    live = M.live_signals(_BARS, {"^GSPC": 125.0, "^VIX": 10.0, "SPY": 110.0, "IEF": 100.0})
    assert live["momentum_125d"] == pytest.approx(125 / ((124 * 100 + 125) / 125) - 1)
    assert live["vix_vs_50d"] == pytest.approx(10 / ((49 * 20 + 10) / 50) - 1)
    assert live["safe_haven_20d"] == pytest.approx(0.10)


@pytest.mark.parametrize("bad", [0.0, -5.0, float("nan"), float("inf")])
def test_a_nonsense_live_level_is_ignored(bad):
    assert M.live_signals(_BARS, {"^GSPC": bad})["momentum_125d"] is None


def test_too_few_bars_leave_a_live_signal_empty():
    bars = dict(_BARS, **{"^GSPC": [100.0] * 50})
    assert M.live_signals(bars, {"^GSPC": 101.0})["momentum_125d"] is None


def test_live_on_a_session_day_replaces_and_on_the_next_appends():
    rows = _rows(3)
    replaced = M.apply_live(rows, {"momentum_125d": 9.0}, today="d0002")
    assert len(replaced) == 3 and replaced[-1]["momentum_125d"] == 9.0
    assert rows[-1]["momentum_125d"] != 9.0, "the input is not mutated"
    appended = M.apply_live(rows, {"momentum_125d": 9.0}, today="d0003")
    assert len(appended) == 4 and appended[-1]["dt"] == "d0003"
    assert appended[-1]["breadth_200d"] == rows[-1]["breadth_200d"]


def test_a_live_signal_that_could_not_be_computed_keeps_the_stored_one():
    rows = _rows(3)
    out = M.apply_live(rows, {"momentum_125d": None, "vix_vs_50d": -0.5}, today="d0002")
    assert out[-1]["momentum_125d"] == rows[-1]["momentum_125d"] and out[-1]["vix_vs_50d"] == -0.5

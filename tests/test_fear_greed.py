"""Per-stock Fear & Greed: composing the sentiment components into one score."""
from __future__ import annotations

from src.api import fear_greed as fg


def series(**cols) -> list[dict]:
    """Build an oldest-first series from equal-length columns."""
    n = len(next(iter(cols.values())))
    return [{k: cols[k][i] for k in cols} | {"dt": f"2026-01-{i+1:02d}"} for i in range(n)]


def test_labels_follow_the_familiar_bands():
    assert fg.label_for(5) == "Extreme Fear"
    assert fg.label_for(30) == "Fear"
    assert fg.label_for(50) == "Neutral"
    assert fg.label_for(70) == "Greed"
    assert fg.label_for(90) == "Extreme Greed"


def test_a_flat_history_reads_neutral_not_extreme():
    """Every observation identical means the series carries no signal. Returning
    0 or 100 would present 'nothing has changed' as a panic or a mania."""
    assert fg.percentile_of(5.0, [5.0] * 40) == 50.0


def test_a_fear_component_is_inverted():
    """Being in the 90th percentile of your own put/call ratios is extreme FEAR.
    Scoring it as greed would inverte the gauge for every options input."""
    put_call = fg.Component("put_call_oi", "Put/call", high_is_greed=False, family="options")
    rsi = fg.Component("rsi_14", "RSI", high_is_greed=True, family="price")
    history = [float(i) for i in range(100)]

    high_pc = fg.score_component(put_call, 95.0, history)
    high_rsi = fg.score_component(rsi, 95.0, history)
    assert high_pc.score < 20, f"a high put/call must read as fear, got {high_pc.score}"
    assert high_rsi.score > 80, f"a high RSI must read as greed, got {high_rsi.score}"


def test_a_component_with_too_little_history_is_dropped_not_guessed():
    """A percentile against three observations looks exactly like a real score,
    and a gauge cannot show the difference."""
    comp = fg.Component("rsi_14", "RSI", True, "price")
    assert fg.score_component(comp, 50.0, [1.0, 2.0, 3.0]) is None
    assert fg.score_component(comp, 50.0, [float(i) for i in range(fg.MIN_HISTORY)]) is not None


def test_a_thin_component_lowers_confidence_and_is_named():
    """Two components out of seven is an indication, not a reading — and the
    caller must be able to see WHICH were missing."""
    rows = series(rsi_14=[float(i % 70) for i in range(60)])
    out = fg.compose(rows)
    assert out.score is not None
    assert out.confidence < 30, "one of seven components cannot be high confidence"
    assert any("Put/call" in m for m in out.missing)


def test_the_scored_point_is_excluded_from_its_own_history():
    """Otherwise every value sits at or below itself, and the newest observation
    could never read as extreme — the gauge would be permanently damped."""
    rising = series(rsi_14=[float(i) for i in range(60)])
    out = fg.compose(rising)
    rsi = next(c for c in out.components if c.key == "rsi_14")
    assert rsi.score == 100.0, "a new all-time high must read as extreme greed"
    assert rsi.observations == 59, "the point being scored is not part of its own history"


def test_no_data_is_unavailable_not_neutral():
    """A gauge cannot distinguish 'calm' from 'unknown'; the payload must."""
    assert fg.compose([]).score is None
    assert fg.compose([]).label == "Unavailable"
    only_nulls = series(rsi_14=[None] * 60)
    assert fg.compose(only_nulls).score is None


def test_history_is_point_in_time():
    """A score shown for last month must be the score that would have been shown
    last month. A history that re-rates itself with hindsight is worse than none."""
    rows = series(rsi_14=[float(i % 50) for i in range(120)])
    hist = fg.history_scores(rows, window=60)
    assert hist, "a 120-day series should produce scores"
    # Truncating the series must not change the scores already emitted for the
    # dates that remain — that is what point-in-time means.
    earlier = fg.history_scores(rows[:100], window=60)
    common = {h["dt"] for h in hist} & {h["dt"] for h in earlier}
    assert common
    by_dt = {h["dt"]: h["score"] for h in hist}
    for h in earlier:
        if h["dt"] in common:
            assert by_dt[h["dt"]] == h["score"], f"{h['dt']} changed with hindsight"


def _options_stop(after_price: int, days: int = 75) -> list[dict]:
    """RSI every day; put/call and skew only until `after_price` rows before the end."""
    last = days - after_price
    return series(rsi_14=[float(i % 50) for i in range(days)],
                  put_call_oi=[float(i % 7) if i < last else None for i in range(days)],
                  iv_skew=[float(i % 5) if i < last else None for i in range(days)])


def test_a_reading_that_stopped_is_missing_not_todays():
    """The options feed ended on 18 November 2026, and a month later every
    score still counted that day's put/call ratio and skew as current."""
    out = fg.compose(_options_stop(30))
    assert [c.key for c in out.components] == ["rsi_14"]
    assert out.score == fg.compose(series(rsi_14=[float(i % 50) for i in range(75)])).score
    assert out.confidence == round(100 / 7, 1)
    assert "Put/call open interest (last reading 2026-01-45)" in out.missing
    assert "Options skew (last reading 2026-01-45)" in out.missing


def test_a_reading_a_few_sessions_old_still_counts():
    keys = {c.key for c in fg.compose(_options_stop(fg.MAX_SESSIONS_BEHIND)).components}
    assert keys == {"rsi_14", "put_call_oi", "iv_skew"}
    keys = {c.key for c in fg.compose(_options_stop(fg.MAX_SESSIONS_BEHIND + 1)).components}
    assert keys == {"rsi_14"}


def test_the_history_drops_a_stopped_reading_from_the_day_it_is_too_old():
    rows = _options_stop(30)
    hist = {h["dt"]: h["score"] for h in fg.history_scores(rows)}
    rsi_only = {h["dt"]: h["score"] for h in fg.history_scores(
        [{"dt": r["dt"], "rsi_14": r["rsi_14"]} for r in rows])}
    # Last read on day 45: counted up to day 50, not after.
    assert hist["2026-01-50"] != rsi_only["2026-01-50"]
    assert all(hist[f"2026-01-{d}"] == rsi_only[f"2026-01-{d}"] for d in range(51, 76))

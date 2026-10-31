import math

import polars as pl
import pytest

from src.transform.ratings import model as M

RATING = {
    "link": "identity", "orientation": 1, "min_coverage": 0.6, "exclude_lenders": False,
    "anchors": [[-0.10, 0], [0.0, 20], [0.05, 40], [0.10, 60], [0.20, 80], [0.35, 100]],
    "intercept": 0.05,
    "inputs": [
        {"key": "a", "lo": -1.0, "hi": 1.0, "transform": "raw", "coef": 0.10, "center": 0.0, "scale": 1.0},
        {"key": "b", "lo": 0.0, "hi": 10.0, "transform": "sector_pct", "coef": 0.0, "center": 0.5, "scale": 0.25},
    ],
}


def feats(rows):
    return pl.DataFrame(rows, schema={"symbol": pl.Utf8, "sic": pl.Utf8, "a": pl.Float64, "b": pl.Float64},
                        orient="row")


def test_interpolate_clamps_and_is_linear():
    an = RATING["anchors"]
    assert M.interpolate(an, -1.0) == 0
    assert M.interpolate(an, 1.0) == 100
    assert M.interpolate(an, 0.075) == pytest.approx(50)


def test_interpolate_handles_decreasing_scores():
    an = [[0.01, 100], [0.03, 80], [0.60, 0]]
    assert M.interpolate(an, 0.02) == pytest.approx(90)
    assert M.interpolate(an, 0.9) == 0


def test_labels_follow_the_bands():
    assert [M.label_for(s) for s in (80, 79.9, 60, 40, 39.9, 20, 19.9)] == [
        "excellent", "good", "good", "neutral", "poor", "poor", "very_poor"]


def test_clip_then_identity_link_and_anchor():
    f = feats([("X", "3571", 5.0, 1.0)])  # a clips to 1.0
    uni = pl.Series([True])
    s = M.score(M.prepare(f, RATING, uni), RATING, uni).row(0, named=True)
    assert s["prediction"] == pytest.approx(0.05 + 0.10 * 1.0)
    assert s["score"] == pytest.approx(M.interpolate(RATING["anchors"], 0.15))
    assert s["imp__a"] == pytest.approx(0.10)


def test_missing_input_is_imputed_at_the_sector_median_and_counted():
    f = feats([("X", "3571", None, 1.0), ("Y", "3572", 0.4, 2.0), ("Z", "3573", 0.2, 3.0)])
    uni = pl.Series([True, True, True])
    p = M.prepare(f, RATING, uni)
    x = p.filter(pl.col("symbol") == "X").row(0, named=True)
    assert x["a"] == pytest.approx(0.3)          # median of the sector's 0.4 and 0.2
    assert x["a__raw"] is None
    # weighted by |coef|: a carries all the weight, so X has none of it
    assert x["coverage"] == pytest.approx(0.0)
    s = M.score(p, RATING, uni)
    assert s.filter(pl.col("symbol") == "X")["score"][0] is None


def test_sector_pct_ranks_within_the_universe_sector():
    f = feats([("A", "3571", 0.0, 1.0), ("B", "3572", 0.0, 2.0), ("C", "3573", 0.0, 3.0),
               ("D", "3574", 0.0, 100.0)])
    uni = pl.Series([True, True, True, False])  # D is outside the universe
    p = M.prepare(f, RATING, uni)
    got = dict(zip(p["symbol"], p["b"]))
    assert got["A"] == pytest.approx(1 / 3) and got["C"] == pytest.approx(1.0)
    assert got["D"] == pytest.approx(1.0)        # 10 clipped, above every member


def test_rank_link_scores_by_percentile_in_the_universe():
    r = dict(RATING, link="rank", anchors=[])
    f = feats([("A", "3571", -0.5, 1.0), ("B", "3571", 0.0, 1.0), ("C", "3571", 0.5, 1.0)])
    uni = pl.Series([True, True, True])
    s = M.score(M.prepare(f, r, uni), r, uni)
    assert list(s["score"]) == pytest.approx([100 / 3, 200 / 3, 100.0])


def test_logistic_link_and_negative_orientation():
    r = dict(RATING, link="logistic", orientation=-1, intercept=-3.0,
             anchors=[[0.01, 100], [0.03, 80], [0.07, 60], [0.15, 40], [0.30, 20], [0.60, 0]])
    f = feats([("A", "3571", 1.0, 1.0)])
    uni = pl.Series([True])
    s = M.score(M.prepare(f, r, uni), r, uni).row(0, named=True)
    pd_ = 1 / (1 + math.exp(-(-3.0 + 0.10)))
    assert s["prediction"] == pytest.approx(pd_)
    assert s["imp__a"] == pytest.approx(-0.10)   # more distress hurts the rating


def test_unfitted_spec_weights_inputs_equally_for_coverage():
    r = dict(RATING, inputs=[dict(i, coef=0.0) for i in RATING["inputs"]])
    f = feats([("X", "3571", None, 1.0)])
    p = M.prepare(f, r, pl.Series([True]))
    assert p["coverage"][0] == pytest.approx(0.5)


def test_spec_file_loads_and_serves_four_ratings():
    spec = M.load_spec()
    assert {r.get("served_as", n) for n, r in spec["ratings"].items()} == {"growth", "quality", "health", "momentum"}


def test_momentum_is_fitted_and_ranks_its_one_input():
    from src.transform.ratings import run as R
    m = M.load_spec()["ratings"]["momentum"]
    assert R.fitted(m) and m["link"] == "rank"
    assert [i["key"] for i in m["inputs"]] == ["ret6_risk_adj"] and m["inputs"][0]["coef"] > 0


def _tiered():
    return dict(RATING, tiers=[
        {"name": "small", "max_mcap": 1e9, "intercept": 0.0, "coef": {"a": 0.10, "b": 0.0}},
        {"name": "large", "max_mcap": None, "intercept": 0.02, "coef": {"a": 0.30, "b": 0.0}}])


def test_a_tiered_rating_scores_each_company_with_its_size_tier():
    r = _tiered()
    f = feats([("S", "3571", 0.5, 1.0), ("L", "3571", 0.5, 1.0)]).with_columns(pl.Series("mcap", [5e8, 5e10]))
    uni = pl.Series([True, True])
    s = M.score(M.prepare(f, r, uni), r, uni)
    got = dict(zip(s["symbol"], s["prediction"]))
    assert got["S"] == pytest.approx(0.05)
    assert got["L"] == pytest.approx(0.02 + 0.15)
    assert dict(zip(s["symbol"], s["imp__a"]))["L"] == pytest.approx(0.15)


def test_a_tiered_rating_weights_coverage_by_the_mean_coefficient():
    r = _tiered()
    f = feats([("S", "3571", None, 1.0)]).with_columns(pl.Series("mcap", [5e8]))
    assert M.prepare(f, r, pl.Series([True]))["coverage"][0] == pytest.approx(0.0)


def test_a_company_without_a_market_cap_takes_the_smallest_tier():
    r = _tiered()
    f = feats([("S", "3571", 0.5, 1.0)]).with_columns(pl.Series("mcap", [None], dtype=pl.Float64))
    s = M.score(M.prepare(f, r, pl.Series([True])), r, pl.Series([True]))
    assert s["prediction"][0] == pytest.approx(0.05)


def test_spec_numbers_parse_as_numbers():
    # YAML 1.1 reads 1.0e9 (no sign in the exponent) as a string.
    spec = M.load_spec()
    assert all(isinstance(t["max"], (int, float)) or t["max"] is None
               for t in spec["ratings"]["growth"]["tiers"])
    assert isinstance(spec["universe"]["min_assets"], (int, float))


def test_issuing_shares_may_not_raise_growth_potential():
    # ADCT: revenue shrinking 27% a year, rated Good on a 36% share issue.
    growth = M.load_spec()["ratings"]["growth"]
    dil = next(i for i in growth["inputs"] if i["key"] == "dilution")
    assert dil.get("sign") == -1
    for t in growth.get("tiers") or []:
        assert t.get("coef", {}).get("dilution", 0.0) <= 0.0


def test_past_growth_may_only_push_growth_potential_its_own_way():
    # ADCT: a -27% three-year CAGR raised its Growth score (mean reversion is
    # real, but a card cannot say shrinking revenue is a reason to expect growth).
    growth = M.load_spec()["ratings"]["growth"]
    for key in ("rev_growth_ttm", "rev_growth_q", "rev_accel", "rev_cagr_3y", "guided_growth", "growth_consistency"):
        assert next(i for i in growth["inputs"] if i["key"] == key).get("sign") == 1, key
        for t in growth.get("tiers") or []:
            assert t.get("coef", {}).get(key, 0.0) >= 0.0, (t["name"], key)


def test_a_small_sector_falls_back_to_its_whole_division():
    # Review finding #2: the fallback pooled only the small SIC-2 groups under a
    # digit, so a company alone in its group ranked first whatever its value.
    rows = [(f"B{i}", "3571", 0.0, 1.0 + i) for i in range(12)] + [("X", "3990", 0.0, 0.5)]
    f = feats(rows)
    uni = pl.Series([True] * len(rows))
    p = M.prepare(f, RATING, uni)
    assert p.filter(pl.col("symbol") == "X")["sector"][0] == "3"
    assert p.filter(pl.col("symbol") == "X")["b"][0] < 0.2      # the lowest of 13, not the top


def test_a_division_still_too_small_uses_the_universe():
    rows = [(f"B{i}", "3571", 0.0, 1.0 + i) for i in range(12)] + [("X", "7990", 0.0, 0.5)]
    p = M.prepare(feats(rows), RATING, pl.Series([True] * len(rows)))
    assert p.filter(pl.col("symbol") == "X")["sector"][0] == "*"


def test_tiers_can_be_set_by_filed_revenue():
    # Spec §12: Growth's size tiers by TTM revenue, not a price-based market cap.
    r = dict(RATING, tier_by="rev_ttm", tiers=[
        {"name": "small", "max": 3e8, "intercept": 0.0, "coef": {"a": 0.10, "b": 0.0}},
        {"name": "large", "max": None, "intercept": 0.02, "coef": {"a": 0.30, "b": 0.0}}])
    f = feats([("S", "3571", 0.5, 1.0), ("L", "3571", 0.5, 1.0)]).with_columns(pl.Series("rev_ttm", [1e8, 5e9]))
    uni = pl.Series([True, True])
    s = M.score(M.prepare(f, r, uni), r, uni)
    got = dict(zip(s["symbol"], s["prediction"]))
    assert got["S"] == pytest.approx(0.05) and got["L"] == pytest.approx(0.17)


SCORECARD = {"link": "scorecard", "orientation": 1, "min_coverage": 0.5, "exclude_lenders": False,
             "anchors": [], "intercept": 0.0,
             "inputs": [{"key": "a", "lo": -10, "hi": 10, "transform": "raw", "weight": 3.0,
                         "points": [[0.0, 0], [1.0, 100]]},
                        {"key": "b", "lo": -10, "hi": 10, "transform": "raw", "weight": 1.0,
                         "points": [[0.0, 100], [2.0, 0]]}]}


def test_a_scorecard_is_the_weighted_mean_of_its_published_points():
    # Insurer Health: too few insurer failures to fit a model, so fixed thresholds.
    f = feats([("X", "6331", 0.5, 1.0), ("Y", "6331", None, 1.0)])
    uni = pl.Series([True, True])
    s = {r["symbol"]: r for r in M.score(M.prepare(f, SCORECARD, uni), SCORECARD, uni).iter_rows(named=True)}
    assert s["X"]["score"] == pytest.approx((3 * 50 + 1 * 50) / 4)
    # a missing input is left out, never imputed: Y is scored on b alone, but below the coverage floor
    assert s["Y"]["score"] is None
    assert s["X"]["imp__a"] == pytest.approx(0.0) and s["X"]["imp__b"] == pytest.approx(0.0)


def test_a_scorecard_factor_helps_or_hurts_by_its_points():
    f = feats([("X", "6331", 1.0, 2.0)])
    uni = pl.Series([True])
    s = M.score(M.prepare(f, SCORECARD, uni), SCORECARD, uni).row(0, named=True)
    assert s["score"] == pytest.approx(75.0)
    assert s["imp__a"] > 0 > s["imp__b"]

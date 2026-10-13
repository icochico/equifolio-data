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


def test_spec_file_loads_and_names_three_ratings():
    spec = M.load_spec()
    assert set(spec["ratings"]) == {"growth", "quality", "health"}

import json
from datetime import date

import polars as pl
import pytest

from src.transform.ratings import run as R

SPEC = {"model_version": 3, "ratings": {"growth": {
    "link": "identity", "orientation": 1, "min_coverage": 0.6, "exclude_lenders": False,
    "anchors": [[-0.1, 0], [0.35, 100]], "intercept": 0.0,
    "inputs": [{"key": "a", "label": "A", "unit": "frac", "lo": -1, "hi": 1, "transform": "raw",
                "coef": 0.1, "center": 0, "scale": 1},
               {"key": "b", "label": "B", "unit": "frac", "lo": -1, "hi": 1, "transform": "raw",
                "coef": 0.0, "center": 0, "scale": 1}]},
    "health": {"link": "logistic", "orientation": -1, "min_coverage": 0.6, "exclude_lenders": True,
               "anchors": [[0.01, 100], [0.6, 0]], "intercept": -3.0,
               "inputs": [{"key": "a", "label": "A", "unit": "frac", "lo": -1, "hi": 1,
                           "transform": "raw", "coef": 0.5, "center": 0, "scale": 1}]}}}


def feats(rows):
    cols = {"symbol": pl.Utf8, "sic": pl.Utf8, "a": pl.Float64, "b": pl.Float64, "in_universe": pl.Boolean,
            "in_value_universe": pl.Boolean, "is_lender": pl.Boolean, "period_end": pl.Utf8,
            "ps_yield": pl.Float64, "fcf_yield": pl.Float64, "earnings_yield": pl.Float64}
    return pl.DataFrame(rows, schema=cols, orient="row")


def test_rows_carry_score_version_and_ranked_factors():
    f = feats([("X", "3571", 0.2, None, True, True, False, "2026-06-30", 0.1, 0.05, 0.04)])
    rows = {(r[0], r[1]): r for r in R.rows_for(f, SPEC, date(2026, 10, 12))}
    sym, rating, as_of, score, pred, ver, reason, factors = rows[("X", "growth")]
    assert ver == 3 and reason == "" and score is not None
    fs = json.loads(factors)
    assert fs[0]["key"] == "a" and fs[0]["impact"] > 0 and fs[0]["period_end"] == "2026-06-30"
    assert fs[1]["imputed"] is True and fs[1]["value"] is None


def test_lenders_are_not_rated_on_health():
    f = feats([("JPM", "6022", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04)])
    rows = {(r[0], r[1]): r for r in R.rows_for(f, SPEC, date(2026, 10, 12))}
    r = rows[("JPM", "health")]
    assert r[3] is None and "Banks" in r[6]


def test_low_coverage_says_why():
    f = feats([("X", "3571", None, None, True, True, False, "2026-06-30", None, None, None)])
    rows = {(r[0], r[1]): r for r in R.rows_for(f, SPEC, date(2026, 10, 12))}
    assert rows[("X", "growth")][3] is None
    assert rows[("X", "growth")][6] == "Too few of its inputs are filed"


def test_valuation_inputs_are_sector_percentiles_in_the_value_universe():
    rows = [(f"S{i}", "3571", 0.0, 0.0, True, True, False, "2026-06-30", 0.01 * i, 0.01 * i, 0.01 * i)
            for i in range(1, 11)]
    out = {r[0]: r for r in R.rows_for(feats(rows), SPEC, date(2026, 10, 12)) if r[1] == "valuation_inputs"}
    top = {f["key"]: f for f in json.loads(out["S10"][7])}
    assert top["ps_yield"]["pct"] == 1.0 and top["ps_yield"]["value"] == 0.1


def test_a_lender_is_told_why_each_rating_does_not_apply():
    spec = dict(SPEC, ratings=dict(SPEC["ratings"], quality=dict(SPEC["ratings"]["growth"], link="rank", anchors=[],
                                                                 exclude_lenders=True)))
    f = feats([("JPM", "6022", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04)])
    rows = {(r[0], r[1]): r for r in R.rows_for(f, spec, date(2026, 10, 12))}
    assert "regulatory capital" in rows[("JPM", "health")][6]
    assert "gross profit" in rows[("JPM", "quality")][6]
    assert rows[("JPM", "quality")][3] is None


def test_ratings_wait_while_metric_values_is_being_rewritten():
    # compute:metrics deletes a run's symbols and re-inserts metric by metric;
    # mid-run, market_cap once covered 14 symbols.
    assert R.unsettled_reason(writers=1, recent_symbols=6000, filers=5000) is not None
    assert R.unsettled_reason(writers=0, recent_symbols=14, filers=5000) is not None
    assert R.unsettled_reason(writers=0, recent_symbols=6000, filers=5000) is None


def test_the_coverage_check_is_relative_to_the_filers():
    # Review finding #7: a fixed 3,000 passed a full rewrite about 40% done.
    assert R.unsettled_reason(writers=0, recent_symbols=3500, filers=5000) is not None
    assert R.unsettled_reason(writers=0, recent_symbols=4600, filers=5000) is None


def test_health_without_a_resellable_price_says_so():
    f = feats([("X", "3571", 0.2, 0.1, True, True, False, "2026-06-30", None, None, None)]).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("price"))
    rows = {(r[0], r[1]): r for r in R.rows_for(f, SPEC, date(2026, 10, 12))}
    assert rows[("X", "health")][3] is None
    assert rows[("X", "health")][6] == R.NOT_RATED_NO_PRICE


def test_an_insurers_growth_carries_the_revenue_caveat():
    # LMND: revenue +65% guided against premium +32% — an insurer's revenue moves
    # with how much it cedes to reinsurers.
    f = feats([("LMND", "6331", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04),
               ("X", "3571", 0.2, 0.1, True, True, False, "2026-06-30", 0.1, 0.05, 0.04)])
    rows = {(r[0], r[1]): r for r in R.rows_for(f, SPEC, date(2026, 10, 12))}
    keys = lambda s: [x["key"] for x in json.loads(rows[(s, "growth")][7])]  # noqa: E731
    assert R.INSURER_NOTE in keys("LMND") and R.INSURER_NOTE not in keys("X")


def test_a_financials_valuation_inputs_say_so():
    # LMND: valued through a revenue multiple, the wrong lens for an insurer;
    # the API holds Valuation at Neutral when it sees this marker.
    f = feats([("LMND", "6331", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04),
               ("X", "3571", 0.2, 0.1, True, True, False, "2026-06-30", 0.1, 0.05, 0.04)])
    vi = {r[0]: [x["key"] for x in json.loads(r[7])] for r in R.rows_for(f, SPEC, date(2026, 10, 12))
          if r[1] == "valuation_inputs"}
    assert R.FINANCIAL_MARKER in vi["LMND"] and R.FINANCIAL_MARKER not in vi["X"]


def _ins_spec():
    q = dict(SPEC["ratings"]["growth"], link="rank", anchors=[], exclude_lenders=True)
    qi = dict(q, applies_to="insurer", served_as="quality", exclude_lenders=False)
    hi = {"link": "scorecard", "orientation": 1, "min_coverage": 0.5, "exclude_lenders": False,
          "applies_to": "insurer", "served_as": "health", "anchors": [], "intercept": 0.0,
          "inputs": [{"key": "a", "label": "A", "unit": "x", "lo": -1, "hi": 1, "transform": "raw",
                      "weight": 1.0, "points": [[-1, 0], [1, 100]]}]}
    return dict(SPEC, ratings={"growth": SPEC["ratings"]["growth"], "quality": q, "health": SPEC["ratings"]["health"],
                               "quality_insurer": qi, "health_insurer": hi})


def test_insurers_are_rated_by_the_insurer_models_and_banks_still_are_not():
    f = feats([("LMND", "6331", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04),
               ("JPM", "6022", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04),
               ("X", "3571", 0.2, 0.1, True, True, False, "2026-06-30", 0.1, 0.05, 0.04)]).with_columns(
        pl.Series("is_insurer", [True, False, False]), pl.lit(10.0).alias("price"))
    rows = R.rows_for(f, _ins_spec(), date(2026, 10, 12))
    by = {(r[0], r[1]): r for r in rows}
    assert {r[1] for r in rows} == {"growth", "quality", "health", "valuation_inputs"}   # served names only
    assert sum(1 for r in rows if r[0] == "LMND" and r[1] == "quality") == 1
    assert by[("LMND", "health")][3] == pytest.approx(60.0)                              # the scorecard
    assert "Banks" in by[("JPM", "quality")][6] and "Banks" in by[("JPM", "health")][6]
    assert by[("X", "quality")][3] is not None


def test_the_insurer_note_says_whether_growth_was_read_from_premiums():
    # The API words an insurer's growth in premiums only when premiums fed it;
    # one without filed premiums is still read from revenue.
    f = feats([("LMND", "6331", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04),
               ("ROOT", "6331", 0.2, 0.1, True, True, True, "2026-06-30", 0.1, 0.05, 0.04)]).with_columns(
        pl.Series("growth_on_premiums", [True, False]))
    rows = {(r[0], r[1]): r for r in R.rows_for(f, SPEC, date(2026, 10, 12))}
    note = lambda s: next(x for x in json.loads(rows[(s, "growth")][7]) if x["key"] == R.INSURER_NOTE)  # noqa: E731
    assert note("LMND")["value"] == 1.0 and note("ROOT")["value"] is None


MOMENTUM = {"link": "rank", "orientation": 1, "min_coverage": 0.6, "exclude_lenders": False, "intercept": 0.0,
            "inputs": [{"key": "ret6_risk_adj", "label": "Trend", "unit": "x", "lo": -6, "hi": 6,
                        "coef": 0.1, "center": 0, "scale": 1, "sign": 1}]}


def _mom_feats(rows):
    f = feats([(s, "3571", 0.0, 0.0, True, True, False, "2026-06-30", 0.1, 0.1, 0.1) for s, *_ in rows])
    return f.with_columns(pl.Series("ret6_risk_adj", [r[1] for r in rows], dtype=pl.Float64),
                          pl.Series("ret_6m", [r[2] for r in rows], dtype=pl.Float64),
                          pl.Series("sigma_12m", [r[3] for r in rows], dtype=pl.Float64))


def test_momentum_without_a_year_of_prices_is_not_rated():
    spec = {"model_version": 8, "ratings": {"momentum": MOMENTUM}}
    f = _mom_feats([("A", 1.5, 0.3, 0.2), ("B", None, None, None), ("C", -0.5, -0.2, 0.4)])
    rows = {r[0]: r for r in R.rows_for(f, spec, date(2026, 10, 30)) if r[1] == "momentum"}
    assert rows["B"][3] is None and rows["B"][6] == R.NOT_RATED_SHORT_HISTORY
    assert rows["A"][3] > rows["C"][3]


def test_momentum_carries_its_return_and_volatility_for_the_words():
    spec = {"model_version": 8, "ratings": {"momentum": MOMENTUM}}
    f = _mom_feats([("A", 1.5, 0.3, 0.2), ("C", -0.5, -0.2, 0.4)])
    rows = {r[0]: r for r in R.rows_for(f, spec, date(2026, 10, 30)) if r[1] == "momentum"}
    fs = {x["key"]: x for x in json.loads(rows["A"][7])}
    assert fs["ret_6m"]["value"] == 0.3 and fs["ret_6m"]["impact"] == 0.0
    assert fs["sigma_12m"]["value"] == 0.2 and fs["sigma_12m"]["unit"] == "frac"


def test_an_unfitted_rating_is_not_served():
    unfitted = {**MOMENTUM, "inputs": [{k: v for k, v in i.items() if k != "coef"} for i in MOMENTUM["inputs"]]}
    spec = {"model_version": 8, "ratings": {"momentum": unfitted}}
    f = _mom_feats([("A", 1.5, 0.3, 0.2), ("C", -0.5, -0.2, 0.4)])
    assert not [r for r in R.rows_for(f, spec, date(2026, 10, 30)) if r[1] == "momentum"]

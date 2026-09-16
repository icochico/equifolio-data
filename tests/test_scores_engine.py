"""Cross-sectional scoring engine: percentile blends + score-of-scores."""
from __future__ import annotations

import scores as S


def test_all_eight_scores_render() -> None:
    ids = S.score_ids()
    assert len(ids) == 8
    for sid in ids:
        assert f"AS {sid}" in S.render_score(sid)


def test_percentile_score_ranks_and_renormalizes() -> None:
    sql = S.render_score("financial_health_score")
    # Ranked over a quarter BUCKET, not the exact fiscal date. Partitioning on
    # `dt` put NVIDIA — period ending 25 January — in a cohort of three, where
    # the percentile can only come out 0, 50 or 100.
    assert "rank() OVER (PARTITION BY metric, bucket ORDER BY value ASC)" in sql
    assert "sum(w * p) / nullIf(sum(w), 0)" in sql       # present-weight renormalization
    assert "metric IN ('interest_coverage', 'current_ratio', 'debt_to_ebitda', 'debt_to_equity')" in sql


def test_negative_weights_invert_percentile() -> None:
    sql = S.render_score("financial_health_score")
    # leverage factors (negative weight) use 1 - pctile
    assert "metric IN ('debt_to_ebitda', 'debt_to_equity'), 1 - pctile, pctile" in sql


def test_compounder_is_weighted_avg_of_subscores() -> None:
    sql = S.render_score("compounder_score")
    assert "FROM scores_wide" in sql
    assert "0.35 * growth_score" in sql
    assert "0.35 * profitability_score" in sql


def test_registry_still_valid_with_weights() -> None:
    import registry as R

    assert R.validate(R.load()) == []



def test_percentile_ranks_within_a_quarter_bucket_not_an_exact_date():
    """Exact-date partitioning ranked companies against near-empty cohorts.

    Fiscal period ends scatter across the calendar. Partitioning on `dt` alone
    put NVIDIA (period ending 25 January) in a cohort of THREE, where
    `(rank-1)/(count-1)` can only yield 0, 0.5 or 1 — so its growth percentile
    was noise. It scored 70 while Lumentum, growing revenue a fifth as fast with
    EPS shrinking 48% a year, scored 100.
    """
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "metrics", "engine"))
    import scores as SC

    sql = SC.render_score("growth_score")
    assert "PARTITION BY metric, bucket" in sql, (
        "ranking must not partition on the exact fiscal date"
    )
    assert "toStartOfQuarter(dt + INTERVAL 45 DAY)" in sql, (
        "the 45-day shift is what lands a 31 July year-end in the 30 June cohort"
    )
    assert "PARTITION BY metric, dt" not in sql

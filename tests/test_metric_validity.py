"""Ratios on a near-zero or negative base are stored as not meaningful."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "metrics" / "engine"))

import executors as E  # noqa: E402
import registry as R  # noqa: E402

from src.load import compute  # noqa: E402


def test_margins_and_returns_declare_a_plausible_range():
    reg = R.load()
    for mid in ("gross_margin", "operating_margin", "net_margin", "fcf_margin",
                "ebitda_margin", "roe", "roic"):
        lo, hi = reg.metrics[mid].valid_range
        assert lo < 0 < hi
    assert reg.metrics["gross_margin"].valid_range == (-100.0, 100.0)
    assert reg.metrics["pe_ratio"].valid_range is None


def test_the_range_is_enforced_where_metrics_are_written():
    reg = R.load()
    sql = compute._insert_metric("fcf_margin", reg, "auto", "2026-10-08")
    if sql is None:  # fcf_margin may be executor-backed
        sql = compute._insert_metric("fcf_margin", reg, "executor", "2026-10-08")
    assert ("if(isFinite(fcf_margin) AND fcf_margin BETWEEN -1000.0 AND 100.0, "
            "fcf_margin, nan)") in sql
    roe = compute._insert_metric("roe", reg, "executor", "2026-10-08")
    assert "BETWEEN -500.0 AND 500.0" in roe
    # An unbounded metric still drops non-finite values.
    pe = compute._insert_metric("pe_ratio", reg, "executor", "2026-10-08")
    assert "AND isFinite(pe_ratio)" in pe


def test_returns_need_a_positive_base():
    """Negative equity turns a profit into a negative ROE; it is null instead."""
    for mid in ("roe", "roa", "roce", "roic"):
        sql = E.EXECUTORS[mid]()
        assert ") > 0, (" in sql and "* 100, nan)" in sql


def test_long_term_debt_is_carried_only_into_periods_that_reported_current_debt():
    """Baxter's 10-Qs tag short-term borrowings and no long-term line; its
    year-end long-term debt stands in, never older than two quarters."""
    sql = compute._carried_debt_sql(["BAX"])
    assert "WHERE field = 'debt_current'" in sql          # the period reported debt
    assert "LEFT ANTI JOIN" in sql                         # ...and no long-term line
    assert "'debt_noncurrent' AS field" in sql             # only long-term is carried
    assert "c.period_end >= n.period_end" in sql           # from an earlier or same-day figure
    assert "if(c.period_type = 'annual', 400, 200)" in sql
    assert "symbol IN ('BAX')" in sql
    # Rolled forward by long-term debt issued and repaid since, never copied.
    assert "n.v + (fc.cum - fn.cum) AS value" in sql
    assert "field IN ('debt_issued', 'debt_repaid')" in sql
    assert sql.rstrip().endswith("WHERE value > 0")


def test_both_pivots_read_the_carried_debt():
    reg = R.load()
    assert "debt_noncurrent' AS field" in compute._facts_wide_sql(reg, ["BAX"])
    assert "debt_noncurrent' AS field" in compute._quarterly_snapshot_sql()


def test_net_debt_survives_a_missing_short_term_investments_line():
    import compile_sql as CS
    sql = CS.inline("net_debt", R.load())
    assert "coalesce(f.short_term_investments, 0)" in sql

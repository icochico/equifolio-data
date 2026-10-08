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

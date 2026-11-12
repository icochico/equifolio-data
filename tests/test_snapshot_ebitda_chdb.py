"""Trailing EBITDA in the valuation snapshot: the same rule as the EBITDA metric."""
from __future__ import annotations

import json

import pytest

chdb = pytest.importorskip("chdb")

from src.load import compute as C  # noqa: E402
from tests.test_snapshot_annual_instants_chdb import _FIN, _r  # noqa: E402

_Q = [("2025-12-31", "2026-02-05"), ("2026-03-31", "2026-05-06"),
      ("2026-06-30", "2026-08-12"), ("2026-09-30", "2026-11-05")]


@pytest.fixture(scope="module")
def rows():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS snapebitda")
    s.query("CREATE DATABASE snapebitda ENGINE = Atomic")
    s.query("USE snapebitda")
    s.query(_FIN)
    vals = []
    for pe, filed in _Q:
        # Coherent files no operating-income line: its EBITDA was filled from
        # pretax income plus interest, but EV/EBITDA, which reads this
        # snapshot, stayed NULL from October 2024.
        vals += [_r(pe, "quarterly", f, v, filed, "NOOP") for f, v in
                 (("revenue", 1500e6), ("cost_of_revenue", 950e6), ("pretax_income", 100e6),
                  ("interest_expense", 40e6), ("nonoperating_income", 15e6),
                  ("depreciation_amortization", 140e6))]
        # A lender: no cost of revenue, so pretax plus interest is not its EBIT.
        vals += [_r(pe, "quarterly", f, v, filed, "BANK") for f, v in
                 (("revenue", 900e6), ("pretax_income", 300e6), ("interest_expense", 400e6),
                  ("depreciation_amortization", 20e6))]
        # A filer with an operating line keeps it.
        vals += [_r(pe, "quarterly", f, v, filed, "OPS") for f, v in
                 (("revenue", 500e6), ("cost_of_revenue", 300e6), ("operating_income", 80e6),
                  ("pretax_income", 999e6), ("depreciation_amortization", 10e6))]
    s.query("INSERT INTO financials_std VALUES " + ",".join(vals))
    out = str(s.query(C._quarterly_snapshot_sql(), "JSONEachRow")).strip()
    return {(r["symbol"], r["period_end"]): r for r in map(json.loads, out.splitlines())}


def test_ebitda_falls_back_to_pretax_plus_interest_without_an_operating_line(rows):
    # Less non-operating income: interest income and other gains are no EBIT.
    assert rows[("NOOP", "2026-09-30")]["ttm_ebitda"] == pytest.approx(4 * (100e6 + 40e6 - 15e6 + 140e6))


def test_ebit_without_an_operating_line_leaves_non_operating_income_out(rows):
    assert rows[("NOOP", "2026-09-30")]["ttm_ebit"] == pytest.approx(4 * (100e6 + 40e6 - 15e6))


def test_a_lender_gets_no_ebitda_from_pretax_plus_interest(rows):
    assert rows[("BANK", "2026-09-30")]["ttm_ebitda"] is None


def test_operating_income_comes_first(rows):
    assert rows[("OPS", "2026-09-30")]["ttm_ebitda"] == pytest.approx(4 * (80e6 + 10e6))

"""A trailing year needs the line in all four quarters: ASML's 6-K quarters
since Q2 2025 file revenue and net income but no operating line, and its TTM
EBIT, NOPAT, ROIC and ROCE were one quarter's."""
from __future__ import annotations

import os
import tempfile
from datetime import date, timedelta

import pytest

chdb = pytest.importorskip("chdb")
pl = pytest.importorskip("polars")

import executors as E  # noqa: E402

from src.transform.normalize import standardize_company  # noqa: E402
from src.transform.wide import financials_q_sql  # noqa: E402

_Q = [("2025-01-01", "2025-03-31", "Q1", 2025), ("2025-04-01", "2025-06-30", "Q2", 2025),
      ("2025-07-01", "2025-09-30", "Q3", 2025), ("2025-10-01", "2025-12-31", "Q4", 2025),
      ("2026-01-01", "2026-03-31", "Q1", 2026), ("2026-04-01", "2026-06-30", "Q2", 2026),
      ("2026-07-01", "2026-09-30", "Q3", 2026), ("2026-10-01", "2026-12-31", "Q4", 2026)]


def _pts(vals, which=None):
    return [{"start": s, "end": e, "fp": fp, "fy": fy, "form": "10-Q",
             "filed": (date.fromisoformat(e) + timedelta(days=40)).isoformat(), "val": v}
            for i, ((s, e, fp, fy), v) in enumerate(zip(_Q, vals, strict=True))
            if which is None or i in which]


def _inst(vals):
    return [{"end": e, "fp": fp, "fy": fy, "form": "10-Q",
             "filed": (date.fromisoformat(e) + timedelta(days=40)).isoformat(), "val": v}
            for (_, e, fp, fy), v in zip(_Q, vals, strict=True)]


def _facts(op_quarters, tax_quarters, pretax_quarters=None):
    g = {
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": _pts([100] * 8)}},
        "NetIncomeLoss": {"units": {"USD": _pts([20] * 8)}},
        "OperatingIncomeLoss": {"units": {"USD": _pts([30] * 8, op_quarters)}},
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest":
            {"units": {"USD": _pts([30] * 8, pretax_quarters)}},
        "IncomeTaxExpenseBenefit": {"units": {"USD": _pts([3] * 8, tax_quarters)}},
        "StockholdersEquity": {"units": {"USD": _inst([400] * 8)}},
        "Assets": {"units": {"USD": _inst([1000] * 8)}},
        "LiabilitiesCurrent": {"units": {"USD": _inst([200] * 8)}},
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": _inst([100] * 8)}},
    }
    return {"cik": 937966, "facts": {"us-gaap": g}}


def _latest(cf, metric):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "silver.parquet")
        pl.DataFrame(standardize_company(cf)).write_parquet(path)
        # The test relation lacks the non-operating line the live one carries.
        q = (f"SELECT *, CAST(NULL AS Nullable(Float64)) AS nonoperating_income "
             f"FROM ({financials_q_sql(path, 'ASML')})")
        sql = (f"WITH financials_q AS ({q}) "
               f"SELECT {metric} FROM ({E.render(metric)}) "
               "ORDER BY period_end DESC LIMIT 1 FORMAT CSV")
        out = chdb.query(sql).bytes().decode().strip()
    return None if out in ("", "\\N") else float(out)


ALL = set(range(8))


def test_one_quarter_of_ebit_is_no_trailing_year():
    # Operating income in Q1 2026 only, of the last four quarters.
    # Pretax income too, or EBIT falls back to it.
    cf = _facts(op_quarters={0, 1, 2, 3, 4}, tax_quarters=ALL, pretax_quarters={0, 1, 2, 3, 4})
    for metric in ("nopat", "roic", "roce"):
        assert _latest(cf, metric) is None, metric


def test_four_quarters_of_ebit_still_make_a_year():
    cf = _facts(op_quarters=ALL, tax_quarters=ALL)
    assert _latest(cf, "nopat") == pytest.approx(120 * 0.9)
    assert _latest(cf, "roce") == pytest.approx(120 / 800 * 100)


def test_no_tax_line_is_the_default_rate_not_zero():
    # Pretax income every quarter and tax in none: the rate is unknown, and
    # greatest(NULL, 0) made it 0%.
    cf = _facts(op_quarters=ALL, tax_quarters=set())
    assert _latest(cf, "nopat") == pytest.approx(120 * (1 - 0.21))


def test_tax_rate_is_taken_over_the_quarters_that_file_both():
    # Tax in two of four quarters: 6 over 120 of pretax read 5%; the filed pairs say 10%.
    cf = _facts(op_quarters=ALL, tax_quarters={0, 1, 2, 3, 4, 5})
    assert _latest(cf, "nopat") == pytest.approx(120 * 0.9)

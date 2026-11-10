"""Free cash flow end to end: companyfacts shaped like Doximity's -> silver ->
financials_q -> the rule-of-40 executor in ClickHouse (chdb)."""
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

# Eight quarters of revenue and operating cash flow. PP&E purchases appear in
# one quarter only (a 10-Q that tagged $0 or $62K and three that left the line
# out); capitalised software is filed every quarter.
_Q = [("2024-07-01", "2024-09-30", "Q2", 2025), ("2024-10-01", "2024-12-31", "Q3", 2025),
      ("2025-01-01", "2025-03-31", "Q4", 2025), ("2025-04-01", "2025-06-30", "Q1", 2026),
      ("2025-07-01", "2025-09-30", "Q2", 2026), ("2025-10-01", "2025-12-31", "Q3", 2026),
      ("2026-01-01", "2026-03-31", "Q4", 2026), ("2026-04-01", "2026-06-30", "Q1", 2027)]
REV = [100, 110, 120, 130, 140, 150, 160, 170]
OCF = [40, 44, 48, 52, 56, 60, 64, 68]
SW = [2, 2, 2, 2, 3, 3, 3, 3]


def _pts(vals):
    return [{"start": s, "end": e, "fp": fp, "fy": fy, "form": "10-Q",
             # Forty days on: a filing never precedes the period it reports.
             "filed": (date.fromisoformat(e) + timedelta(days=40)).isoformat(), "val": v}
            for (s, e, fp, fy), v in zip(_Q, vals, strict=True)]


CF = {"cik": 1516513, "facts": {"us-gaap": {
    "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": _pts(REV)}},
    "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": _pts(OCF)}},
    "PaymentsToDevelopSoftware": {"units": {"USD": _pts(SW)}},
    "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [
        {"start": "2026-04-01", "end": "2026-06-30", "fp": "Q1", "fy": 2027, "form": "10-Q",
         "filed": "2026-08-06", "val": 1}]}},
}}}


def test_rule_of_40_counts_four_quarters_of_cash_flow_not_one():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "silver.parquet")
        pl.DataFrame(standardize_company(CF)).write_parquet(path)
        sql = (f"WITH financials_q AS ({financials_q_sql(path, 'DOCS')}) "
               f"SELECT round(rule_of_40, 2) FROM ({E.render('rule_of_40')}) "
               "ORDER BY period_end DESC LIMIT 1 FORMAT CSV")
        got = float(chdb.query(sql).bytes().decode().strip())
    growth = (140 + 150 + 160 + 170) / (100 + 110 + 120 + 130) - 1
    fcf = (56 + 60 + 64 + 68) - (3 + 3 + 3 + 3) - 1
    assert got == pytest.approx(growth * 100 + fcf / 620 * 100, abs=0.01)

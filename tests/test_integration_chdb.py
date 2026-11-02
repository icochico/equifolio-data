"""End-to-end: normalize a companyfacts fixture -> silver -> build financials_q
-> run a metric in ClickHouse (chdb). Skips where chdb/polars aren't installed.
"""
from __future__ import annotations

import os
import tempfile

import pytest

chdb = pytest.importorskip("chdb")
pl = pytest.importorskip("polars")

from src.transform.normalize import standardize_company  # noqa: E402
from src.transform.wide import financials_q_sql  # noqa: E402

CF = {
    "cik": 1,
    "facts": {
        "us-gaap": {
            "Revenues": {"units": {"USD": [
                {"end": "2024-03-31", "fp": "Q1", "fy": 2024, "filed": "2024-04-20", "val": 1000},
                {"end": "2024-06-30", "fp": "Q2", "fy": 2024, "filed": "2024-07-20", "val": 1200},
            ]}},
            "NetIncomeLoss": {"units": {"USD": [
                {"end": "2024-03-31", "fp": "Q1", "fy": 2024, "filed": "2024-04-20", "val": 250},
                {"end": "2024-06-30", "fp": "Q2", "fy": 2024, "filed": "2024-07-20", "val": 300},
            ]}},
        },
        # a mid-quarter dei cover-date row -> a phantom quarter that must be dropped
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            {"end": "2024-05-15", "fp": "Q2", "fy": 2024, "filed": "2024-07-20", "val": 5000},
        ]}}},
    },
}


def test_net_margin_computes_in_clickhouse_and_drops_phantom_quarter():
    rows = standardize_company(CF)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "silver.parquet")
        pl.DataFrame(rows).write_parquet(path)

        fq = financials_q_sql(path, "TEST")
        sql = (f"WITH financials_q AS ({fq}) "
               "SELECT period_end, round(net_income / revenue * 100, 1) AS nm "
               "FROM financials_q ORDER BY period_end FORMAT CSV")
        out = chdb.query(sql).bytes().decode().strip().splitlines()

    assert len(out) == 2  # phantom 2024-05-15 (shares-only) dropped by HAVING
    assert out[0] == '"2024-03-31",25'   # 250/1000
    assert out[1] == '"2024-06-30",25'   # 300/1200

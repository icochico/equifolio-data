"""Normalization: tag fallback, component-sum, sign=abs, PIT restatement dedupe."""
from __future__ import annotations

import importlib

norm = importlib.import_module("src.transform.normalize")

CF = {
    "cik": 320193,
    "facts": {
        "us-gaap": {
            # "Revenues" is the 2nd fallback tag (ASC606 tag absent) -> tests ordering.
            "Revenues": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 100},
                # a LATER-filed restatement of the same period -> should win (PIT).
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-11-01", "val": 110},
                {"end": "2024-03-31", "fp": "Q1", "fy": 2024, "filed": "2024-04-25", "val": 30},
            ]}},
            "NetIncomeLoss": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 20},
            ]}},
            # capex reported negative here -> sign:abs must flip it positive.
            "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": -25},
            ]}},
            # no combined D&A tag -> component sum (8 + 3 = 11).
            "Depreciation": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 8},
            ]}},
            "AmortizationOfIntangibleAssets": {"units": {"USD": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 3},
            ]}},
        },
        "dei": {
            "EntityCommonStockSharesOutstanding": {"units": {"shares": [
                {"end": "2023-12-31", "fp": "FY", "fy": 2023, "filed": "2024-02-01", "val": 1000},
            ]}},
        },
    },
}


def _index(rows):
    return {(r["field"], r["period_end"], r["period_type"]): r for r in rows}


def test_pit_restatement_keeps_latest_filed():
    idx = _index(norm.standardize_company(CF))
    assert idx[("revenue", "2023-12-31", "annual")]["value"] == 110.0  # not 100


def test_period_type_mapping():
    idx = _index(norm.standardize_company(CF))
    assert ("revenue", "2024-03-31", "quarterly") in idx
    assert idx[("revenue", "2024-03-31", "quarterly")]["value"] == 30.0


def test_sign_abs_flips_capex():
    idx = _index(norm.standardize_company(CF))
    assert idx[("capex", "2023-12-31", "annual")]["value"] == 25.0


def test_component_sum_for_da():
    idx = _index(norm.standardize_company(CF))
    row = idx[("depreciation_amortization", "2023-12-31", "annual")]
    assert row["value"] == 11.0
    assert "+" in row["tag"]  # component-sum tag label


def test_dei_shares_outstanding():
    idx = _index(norm.standardize_company(CF))
    assert idx[("shares_outstanding", "2023-12-31", "annual")]["value"] == 1000.0


def test_quarterly_flow_drops_year_to_date_duration():
    # Q2 reports a 3-month (Apr-Jun) AND a 6-month YTD (Jan-Jun) value, same fp/end.
    cf = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2024-04-01", "end": "2024-06-30", "fp": "Q2", "fy": 2024,
         "filed": "2024-07-25", "val": 30},   # the 3-month quarter we want
        {"start": "2024-01-01", "end": "2024-06-30", "fp": "Q2", "fy": 2024,
         "filed": "2024-07-25", "val": 55},   # 6-month YTD -> must be dropped
    ]}}}}}
    idx = _index(norm.standardize_company(cf))
    assert idx[("revenue", "2024-06-30", "quarterly")]["value"] == 30.0


def test_annual_flow_keeps_full_year_not_a_partial():
    cf = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        {"start": "2024-01-01", "end": "2024-12-31", "fp": "FY", "fy": 2024,
         "filed": "2025-02-01", "val": 120},  # full year -> kept
        {"start": "2024-10-01", "end": "2024-12-31", "fp": "FY", "fy": 2024,
         "filed": "2025-02-01", "val": 35},   # a 3-month slice tagged FY -> dropped
    ]}}}}}
    idx = _index(norm.standardize_company(cf))
    assert idx[("revenue", "2024-12-31", "annual")]["value"] == 120.0

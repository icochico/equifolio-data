"""Depreciation & amortization: one figure per year, as on the cash-flow statement.

The figures are the filers' own, from their 10-K companyfacts. D&A is filed
three ways — one total tag, a set of lines, or a total tag placed on one of
the lines — and each has served a wrong EBITDA.
"""
from __future__ import annotations

from src.transform.normalize import standardize_company

START, END = "2025-02-02", "2026-01-31"


def _da(**tags: float) -> float | None:
    us = {t: {"units": {"USD": [{"start": START, "end": END, "val": v * 1e6, "fy": 2026,
                                  "fp": "FY", "form": "10-K", "filed": "2026-03-11"}]}}
          for t, v in tags.items()}
    rows = [r for r in standardize_company({"cik": 1, "facts": {"us-gaap": us, "dei": {}}})
            if r["field"] == "depreciation_amortization" and r["period_type"] == "annual"]
    return round(rows[0]["value"] / 1e6, 1) if rows else None


def test_other_d_and_a_already_holds_depreciation():
    # Marvell FY2026 and AMD: the cash-flow line "depreciation and amortization"
    # is tagged OtherDepreciationAndAmortization, and Depreciation is the PP&E
    # note's figure inside it. Adding both served Marvell 1,512.3 for 1,290.6.
    assert _da(Depreciation=221.7, AmortizationOfIntangibleAssets=942.0,
               OtherDepreciationAndAmortization=348.6) == 1290.6
    assert _da(Depreciation=521.0, AmortizationOfIntangibleAssets=2300.0,
               OtherDepreciationAndAmortization=750.0) == 3050.0


def test_a_total_tag_on_one_line_gives_way_to_the_lines():
    # Marvell FY2023 tags its "other D&A" line, 304.9, as DepreciationAndAmortization
    # too, beside 1,087.4 of intangibles amortization: the tag served 304.9.
    assert _da(DepreciationAndAmortization=304.9, Depreciation=126.8,
               AmortizationOfIntangibleAssets=1087.4,
               OtherDepreciationAndAmortization=304.9) == 1392.3


def test_the_larger_total_tag_is_the_statement_line():
    # Salesforce FY2026: DepreciationDepletionAndAmortization is the PP&E
    # note's 1,200; the cash-flow line is DepreciationAndAmortization, 3,631.
    assert _da(DepreciationDepletionAndAmortization=1200.0,
               DepreciationAndAmortization=3631.0) == 3631.0


def test_a_reported_total_still_beats_rounded_lines():
    # NVIDIA FY2026: the note rounds depreciation to 2.4bn, so the lines sum
    # to 2,888 against the 2,843 the statement reports.
    assert _da(DepreciationDepletionAndAmortization=2843.0, Depreciation=2400.0,
               AmortizationOfIntangibleAssets=488.0) == 2843.0


def test_lines_without_a_total_are_added():
    # Broadcom FY2025.
    assert _da(Depreciation=574.0, AmortizationOfIntangibleAssets=8062.0) == 8636.0


def _quarters(**tags):
    """Tags given as {tag: [(start, end, value_m)]}; quarterly D&A by end."""
    us = {t: {"units": {"USD": [{"start": s, "end": e, "val": v * 1e6, "fy": 2026, "fp": "Q2",
                                  "form": "10-Q", "filed": "2025-09-01"} for s, e, v in pts]}}
          for t, pts in tags.items()}
    return {r["period_end"]: round(r["value"] / 1e6, 1)
            for r in standardize_company({"cik": 1, "facts": {"us-gaap": us, "dei": {}}})
            if r["field"] == "depreciation_amortization" and r["period_type"] == "quarterly"}


def test_a_year_to_date_d_and_a_line_still_holds_the_quarters_depreciation():
    # The cash-flow line is filed six months to date; the note's depreciation
    # for the discrete quarter. Q2 is 180 - 85 = 95 plus amortization, not
    # plus depreciation as well.
    got = _quarters(
        OtherDepreciationAndAmortization=[("2025-02-02", "2025-05-03", 85.0), ("2025-02-02", "2025-08-02", 180.0)],
        Depreciation=[("2025-05-04", "2025-08-02", 50.0)],
        AmortizationOfIntangibleAssets=[("2025-05-04", "2025-08-02", 250.0)])
    assert got["2025-08-02"] == 345.0


def test_a_smaller_other_line_is_not_taken_to_hold_depreciation():
    assert _da(Depreciation=400.0, OtherDepreciationAndAmortization=30.0) == 430.0

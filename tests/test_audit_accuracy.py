"""The weekly accuracy audit: what counts as our defect, and what is a regression."""
from __future__ import annotations

import json
import zipfile

from src.audit import accuracy as A


def _pt(start, end, val, form="10-K", filed="2026-02-20", fp="FY"):
    return {**({"start": start} if start else {}), "end": end, "val": val,
            "form": form, "filed": filed, "fp": fp, "fy": int(end[:4])}


def test_a_regression_needs_a_baseline_and_real_growth():
    assert A.regressions({"drift.value": 500}, {}) == []          # first run
    assert A.regressions({"drift.value": 130}, {"drift.value": 100}) == [
        {"check": "drift.value", "findings": 130, "previous": 100}]
    assert A.regressions({"drift.value": 105}, {"drift.value": 100}) == []  # under 25
    assert A.regressions({"drift.value": 1_050}, {"drift.value": 1_000}) == []  # under 10%
    assert A.regressions({"new.check": 30}, {"drift.value": 1}) == [
        {"check": "new.check", "findings": 30, "previous": 0}]


def test_an_identity_failure_is_ours_only_where_a_field_differs_from_the_filing():
    cf = {"facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [_pt("2025-01-01", "2025-12-31", 1_000_000)]}},
        "CostOfRevenue": {"units": {"USD": [_pt("2025-01-01", "2025-12-31", 400_000)]}},
        "GrossProfit": {"units": {"USD": [_pt("2025-01-01", "2025-12-31", 500_000)]}},
    }}}
    base = {"check": "identity.gross_profit", "period_end": "2025-12-31", "period_type": "annual"}
    # The filer's own figures fail the identity too (400 + 500 != 1,000): not ours.
    filer = {**base, "ours": {"revenue": 1_000_000, "cost_of_revenue": 400_000,
                              "gross_profit": 500_000}}
    assert A._verify(cf, filer) is None
    # Our revenue is not the filed one: ours, and it says which field.
    ours = {**base, "ours": {"revenue": 1_300_000, "cost_of_revenue": 400_000,
                             "gross_profit": 500_000}}
    assert A._verify(cf, ours) == "revenue"


def test_a_company_is_audited_against_the_archive(tmp_path):
    cf = {"cik": 1, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [_pt("2025-01-01", "2025-12-31", 900_000_000)]}},
        "NetIncomeLoss": {"units": {"USD": [
            _pt("2025-01-01", "2025-12-31", 50_000_000),
            # A proxy repeats it rounded; the normalizer ignores it.
            _pt("2025-01-01", "2025-12-31", 51_000_000, form="DEF 14A", filed="2026-04-10")]}},
    }}}
    zpath = tmp_path / "companyfacts.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("CIK0000000001.json", json.dumps(cf))
    A._init(str(zpath), None)
    served = [
        ("AAA", "revenue", "2025-12-31", "annual", 900_000_000.0, "2026-02-20", "Revenues"),
        # A proxy row still served, filed later than the 10-K it rounds.
        ("AAA", "net_income", "2025-12-31", "annual", 51_000_000.0, "2026-04-10", "NetIncomeLoss"),
        # Read from a filing companyfacts does not hold: not judged.
        ("AAA", "revenue", "2026-03-31", "quarterly", 250.0, "2026-05-01", "Revenues"),
    ]
    out = A.audit_company((1, "2021-01-01", "2026-10-19", served, []))
    kinds = {(x["check"], x["field"]) for x in out}
    assert ("drift.superseding", "net_income") in kinds
    assert not any(x["field"] == "revenue" for x in out)


def test_identity_candidates_come_back_verified_and_named(tmp_path):
    cf = {"cik": 2, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [
            _pt("2025-01-01", "2025-12-31", 400_000_000),
            _pt("2025-10-01", "2025-12-31", 100_000_000, form="10-K")]}},
    }}}
    zpath = tmp_path / "companyfacts.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("CIK0000000002.json", json.dumps(cf))
    A._init(str(zpath), None)
    # Our year is not the filed one: a defect of ours, on the annual figure.
    cand = {"check": "identity.quarters_sum", "symbol": "BBB", "period_end": "2025-12-31",
            "period_type": "annual", "field": "revenue", "annual": 450_000_000,
            "quarters": [("2025-12-31", 100_000_000)]}
    out = A.audit_company((2, "2021-01-01", "2026-10-19", [], [cand]))
    hit = [x for x in out if x["check"] == "identity.quarters_sum"]
    assert [(x["symbol"], x["field"]) for x in hit] == [("BBB", "revenue:annual")]


def test_the_filers_balance_figure_comes_from_its_balance_sheet():
    cf = {"facts": {"us-gaap": {
        "Assets": {"units": {"USD": [
            _pt(None, "2023-09-30", 30_790_733, "10-Q", "2023-11-20", "Q3")]}},
        "StockholdersEquity": {"units": {"USD": [
            _pt(None, "2023-09-30", -23_119_668, "10-Q", "2023-11-20", "Q3"),
            _pt(None, "2023-09-30", -286_665_526, "10-Q", "2024-11-13", "Q3")]}},
    }}}
    assert A.sec_value(cf, "stockholders_equity", "2023-09-30", "quarterly") == -23_119_668

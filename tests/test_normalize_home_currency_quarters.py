"""Quarters differenced out of year-to-date figures filed in a home currency."""
import pytest

from src.transform import normalize as norm
from src.transform.fx import FxRates

#: CAD per euro and USD per euro by quarter of 2025: 1 CAD is worth 0.50, 0.60,
#: 0.70 and 0.80 dollars in turn.
_CAD = {"01": 2.0, "04": 1.0 / 0.6, "07": 1.0 / 0.7, "10": 1.25}


def _fx(ccy="CAD"):
    rows = []
    for month, rate in _CAD.items():
        for m in range(int(month), int(month) + 3):
            for day in ("05", "15", "25"):
                rows += [(ccy, f"2025-{m:02d}-{day}", rate), ("USD", f"2025-{m:02d}-{day}", 1.0)]
    return FxRates(rows)


def _pt(start, end, val, form, fp, filed):
    return {"start": start, "end": end, "val": val, "form": form, "fp": fp, "fy": 2025,
            "filed": filed, "accn": f"a-{filed}"}


def _cumulative(vals):
    ends = [("2025-03-31", "10-Q", "Q1", "2025-05-05"), ("2025-06-30", "10-Q", "Q2", "2025-08-05"),
            ("2025-09-30", "10-Q", "Q3", "2025-11-05"), ("2025-12-31", "10-K", "FY", "2026-02-15")]
    return [_pt("2025-01-01", e, v, form, fp, filed)
            for v, (e, form, fp, filed) in zip(vals, ends, strict=True)]


def _company(units, tag="NetCashProvidedByUsedInOperatingActivities"):
    return {"cik": 895728, "facts": {"us-gaap": {tag: {"units": units}}}}


def _quarters(cf, fx, field="operating_cash_flow"):
    return {r["period_end"]: r["value"] for r in norm.standardize_company(cf, fx=fx)
            if r["field"] == field and r["period_type"] == "quarterly"}


def test_cash_flow_filed_in_canadian_dollars_has_all_four_quarters():
    """Enbridge files 10-Qs in CAD: only its first quarter and the year were
    kept, so it had no trailing free cash flow at all."""
    q = _quarters(_company({"CAD": _cumulative([1000, 2500, 3600, 5000])}), _fx())
    assert sorted(q) == ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"]
    # 1,000, 1,500, 1,100 and 1,400 CAD, each at its own quarter's rate.
    assert q["2025-03-31"] == pytest.approx(500)
    assert q["2025-06-30"] == pytest.approx(900)
    assert q["2025-09-30"] == pytest.approx(770, rel=0.01)
    assert q["2025-12-31"] == pytest.approx(1120, rel=0.01)


def test_figures_in_two_currencies_are_never_differenced_against_each_other():
    cad = _cumulative([1000, 2500, 3600, 5000])
    usd = [cad[1] | {"val": 1375, "accn": "b", "filed": "2025-08-06"}]
    q = _quarters(_company({"CAD": [cad[0], cad[2]], "USD": usd}), _fx())
    assert sorted(q) == ["2025-03-31"]


def test_a_currency_restated_for_inflation_is_not_differenced():
    """Under IAS 29 each year-to-date figure is in that date's money."""
    q = _quarters(_company({"TRY": _cumulative([1000, 2500, 3600, 5000])}), _fx("TRY"))
    assert sorted(q) == ["2025-03-31"]


def test_without_rates_a_home_currency_filer_still_has_nothing():
    assert _quarters(_company({"CAD": _cumulative([1000, 2500, 3600, 5000])}), None) == {}


def test_a_recast_year_in_a_home_currency_is_read_as_first_filed():
    """As for a USD filer (IFF): nine months recast after a sale are not set
    against the year as it stood before it."""
    tag = "RevenueFromContractWithCustomerExcludingAssessedTax"
    pts = _cumulative([1000, 2000, 3000, 4000])
    recast = pts[2] | {"val": 2100, "filed": "2026-11-05", "accn": "later", "fy": 2026}
    q = _quarters(_company({"CAD": [*pts, recast]}, tag), _fx(), "revenue")
    assert q["2025-12-31"] == pytest.approx(800, rel=0.01)


def test_a_quarter_filed_in_dollars_stands_over_one_worked_out_in_the_home_currency():
    """SSM moved to USD and filed the year before again at nothing: the older
    euro figures do not put a quarter back."""
    cad = _cumulative([1000, 2500, 3600, 5000])
    usd = [p | {"val": v, "accn": f"u-{p['end']}", "filed": f"2026-{m}-15", "fy": 2026}
           for p, v, m in zip(cad[:3], (500, 500, 500), ("05", "08", "11"), strict=True)]
    q = _quarters(_company({"CAD": cad, "USD": usd}), _fx())
    assert q["2025-06-30"] == 0
    assert q["2025-09-30"] == 0


def test_a_payment_filed_with_either_sign_is_one_payment():
    """Fresenius files its 2018 capital spending as 466 one year and -466 the
    next; nine months less the negative half gave a quarter of 1,198."""
    tag = "PaymentsToAcquirePropertyPlantAndEquipment"
    pts = _cumulative([200, 450, 700, 1000])
    again = [pts[0] | {"val": -200, "filed": "2026-05-05", "accn": "x"},
             pts[1] | {"val": -450, "filed": "2026-08-05", "accn": "y"}]
    q = _quarters(_company({"USD": [*pts, *again]}, tag), None, "capex")
    assert q == {"2025-03-31": 200, "2025-06-30": 250, "2025-09-30": 250, "2025-12-31": 300}


def test_a_worked_out_quarter_of_revenue_comes_from_total_revenue():
    """ORIX tags all its revenue and, apart, the part from contracts; its
    first quarter, worked out of the half year, took the part."""
    def year(vals):
        a, b, c = vals
        return [_pt("2025-01-01", "2025-06-30", a, "10-Q", "Q2", "2025-08-05"),
                _pt("2025-04-01", "2025-06-30", b, "10-Q", "Q2", "2025-08-05"),
                _pt("2025-01-01", "2025-12-31", c, "10-K", "FY", "2026-02-15")]
    cf = {"cik": 1, "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": year((1360, 683, 2814))}},
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": year((619, 316, 1300))}}}}}
    assert _quarters(cf, None, "revenue")["2025-03-31"] == 677


def test_one_sign_is_settled_for_the_whole_year():
    """Southwest filed its 2008 year under both signs and the nine months
    only as a negative: the year alone made positive gave 923 + 765."""
    tag = "PaymentsToAcquirePropertyPlantAndEquipment"
    pts = [p | {"val": -p["val"]} for p in _cumulative([200, 450, 765, 923])]
    pts.append(pts[3] | {"val": 923, "filed": "2027-02-15", "accn": "later", "fy": 2026})
    q = _quarters(_company({"USD": pts}, tag), None, "capex")
    assert q == {"2025-03-31": 200, "2025-06-30": 250, "2025-09-30": 315, "2025-12-31": 158}


def test_the_larger_of_two_worked_out_figures_is_taken_for_revenue_only():
    """For the parts of debt repaid the largest is no more often right."""
    def one(tag, vals):
        return {tag: {"units": {"USD": _cumulative(vals)}}}
    facts = one("RepaymentsOfUnsecuredDebt", (0, 50, 60, 70)) | one("RepaymentsOfNotesPayable", (0, 90, 120, 60))
    q = _quarters({"cik": 1, "facts": {"us-gaap": facts}}, None, "debt_repaid")
    assert q["2025-06-30"] == 50

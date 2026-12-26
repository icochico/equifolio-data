"""A period whose start date was mistyped in one filing: a quarter that reads
as a year, or a year dated from a later month."""
from src.transform.normalize import standardize_company


def _p(start, end, val, form, filed, accn=None):
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed,
            "fp": "FY" if form.startswith("10-K") else "Q1", "fy": int(end[:4]),
            "accn": accn or f"{form}-{filed}"}


def _company(**tags):
    return {"cik": 1, "facts": {"us-gaap": {
        t: {"units": {"USD": pts}} for t, pts in tags.items()}}}


def _served(rows, field):
    return {(r["period_end"], r["period_type"]): r["value"] for r in rows if r["field"] == field}


# NMTC: the 10-Q of February 2021 dates its December 2019 quarter from 10
# January 2019, not 1 October.
NMTC = [
    _p("2019-04-01", "2019-06-30", -1862947, "10-Q", "2019-08-14"),
    _p("2019-10-01", "2019-12-31", -4637066, "10-Q", "2020-02-14"),
    _p("2019-01-10", "2019-12-31", -4637066, "10-Q", "2021-02-16"),
]


def test_a_quarter_dated_from_january_is_not_a_year():
    got = _served(standardize_company(_company(ProfitLoss=NMTC)), "net_income")
    assert got[("2019-12-31", "quarterly")] == -4637066
    assert ("2019-12-31", "annual") not in got


def test_the_other_lines_of_the_same_mistyped_period_go_with_it():
    sbc = [_p("2019-10-01", "2019-12-31", 463084, "10-Q", "2020-02-14"),
           _p("2019-01-10", "2019-12-31", 463084, "10-Q", "2021-02-16")]
    got = _served(standardize_company(_company(ProfitLoss=NMTC, ShareBasedCompensation=sbc)), "sbc")
    assert got == {("2019-12-31", "quarterly"): 463084}


def test_a_charge_taken_in_one_quarter_is_the_year_s_too():
    """Nothing was reported for the other months, so both are right."""
    pts = [_p("2024-10-01", "2024-12-31", 500, "10-Q", "2025-02-10"),
           _p("2024-01-01", "2024-12-31", 500, "10-Q", "2025-05-08")]
    got = _served(standardize_company(_company(ProfitLoss=pts)), "net_income")
    assert got == {("2024-12-31", "quarterly"): 500, ("2024-12-31", "annual"): 500}


def test_a_year_dated_from_a_later_month_makes_no_quarter():
    """ORMP's 10-K of March 2023 dates the year to August 2021 from January."""
    pts = [_p("2020-09-01", "2020-11-30", 674, "10-Q", "2021-01-14"),
           _p("2020-09-01", "2021-05-31", 2020, "10-Q", "2021-07-14"),
           _p("2020-09-01", "2021-08-31", 2703, "10-K", "2021-11-24"),
           _p("2021-01-01", "2021-06-30", 1340, "10-Q", "2022-08-10"),
           _p("2021-01-01", "2021-08-31", 2703, "10-K", "2023-03-06")]
    got = _served(standardize_company(_company(ProfitLoss=pts)), "net_income")
    assert got[("2021-08-31", "quarterly")] == 683


def test_a_year_its_annual_report_files_stands_in_a_10q():
    """A 10-Q repeating the 10-K's year is right; the quarter is the slip."""
    pts = [_p("2023-01-01", "2023-03-31", 40, "10-Q", "2023-05-01"),
           _p("2023-01-01", "2023-12-31", 200, "10-K", "2024-02-20"),
           _p("2023-01-01", "2023-12-31", 200, "10-Q", "2024-05-01"),
           _p("2023-10-01", "2023-12-31", 200, "10-Q", "2024-05-01")]
    got = _served(standardize_company(_company(ProfitLoss=pts)), "net_income")
    assert got[("2023-12-31", "annual")] == 200

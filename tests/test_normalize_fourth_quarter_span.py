"""A fourth quarter taken from the year, not from a mislabelled comparative."""
from src.transform import normalize as norm


def _flow(start, end, val, filed, fp, form="10-Q"):
    return {"start": start, "end": end, "val": val, "form": form, "fp": fp, "fy": 2016,
            "filed": filed, "accn": f"a-{filed}"}


def test_the_fourth_quarter_comes_from_the_year_not_a_mislabelled_comparative():
    """Rise Gold's June 2017 10-Q dated the fourth quarter of 2016 (-144,334)
    from February: less the February-April quarter it read +284,480."""
    pts = [_flow("2015-08-01", "2015-10-31", 1692, "2015-12-15", "Q1"),
           _flow("2015-08-01", "2016-01-31", -60318, "2016-03-16", "Q2"),
           _flow("2015-08-01", "2016-04-30", -489132, "2016-06-14", "Q3"),
           _flow("2016-02-01", "2016-04-30", -428814, "2016-06-14", "Q3"),
           _flow("2016-02-01", "2016-07-31", -144334, "2017-06-14", "Q3"),
           _flow("2015-08-01", "2016-07-31", -633466, "2017-10-27", "FY", "10-K")]
    cf = {"cik": 1424864, "facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": pts}}}}}
    q = {r["period_end"]: r["value"] for r in norm.standardize_company(cf)
         if r["field"] == "net_income" and r["period_type"] == "quarterly"}
    assert q["2016-07-31"] == -144334

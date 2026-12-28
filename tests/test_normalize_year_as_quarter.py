"""A 10-K that files the year's figure with its last quarter's dates."""
from src.transform.normalize import standardize_company


def _p(start, end, val, form, filed):
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed,
            "fp": "FY" if form.startswith("10-K") else "Q3", "fy": int(end[:4]),
            "accn": f"{form}-{filed}"}


def _served(field, unit="USD", **tags):
    rows = standardize_company({"cik": 1, "facts": {"us-gaap": {
        t: {"units": {unit: pts}} for t, pts in tags.items()}}})
    return {(r["period_end"], r["period_type"]): r["value"] for r in rows if r["field"] == field}


Q4 = ("2012-12-31", "quarterly")


def _year(nine, year, filed="2013-02-08", quarter=None):
    return [_p("2012-01-01", "2012-09-30", nine, "10-Q", "2012-10-24"),
            _p("2012-01-01", "2012-12-31", year, "10-K", filed),
            _p("2012-10-01", "2012-12-31", year if quarter is None else quarter, "10-K", filed)]


def test_the_year_dated_as_its_last_quarter_gives_that_quarter():
    """Kinder Morgan's 2012 interest: $1,427M for the year and the quarter."""
    got = _served("interest_expense", InterestExpense=_year(1013, 1427))
    assert got[Q4] == 414
    assert got[("2012-12-31", "annual")] == 1427


def test_a_part_of_a_sum_is_put_right_too():
    """General Dynamics' amortization, one part of its D&A."""
    dep = _year(286, 386, quarter=100)
    got = _served("depreciation_amortization", Depreciation=dep,
                  AmortizationOfIntangibleAssets=_year(172, 234))
    assert got[Q4] == 162


def test_three_quarters_serve_where_no_nine_months_are_filed():
    pts = [_p("2012-01-01", "2012-03-31", 300, "10-Q", "2012-04-24"),
           _p("2012-04-01", "2012-06-30", 310, "10-Q", "2012-07-24"),
           _p("2012-07-01", "2012-09-30", 320, "10-Q", "2012-10-24"), *_year(0, 1300)[1:]]
    assert _served("interest_expense", InterestExpense=pts)[Q4] == 370


def test_the_nine_months_known_with_the_year_are_the_ones_taken_off():
    """A later 10-Q's recast nine months are not on the year's basis (Manitowoc)."""
    pts = _year(258, 344) + [_p("2012-01-01", "2012-09-30", 23, "10-Q", "2013-11-01")]
    assert _served("interest_expense", InterestExpense=pts)[Q4] == 86


def test_a_line_with_nothing_in_the_nine_months_stands():
    got = _served("interest_expense", InterestExpense=_year(0, 500))
    assert got[Q4] == 500


def test_a_quarter_dated_as_the_year_is_not_taken_for_one():
    """The figure is a third of the nine months: it is the quarter's own."""
    got = _served("interest_expense", InterestExpense=_year(300, 105))
    assert got[Q4] == 105



def test_the_quarter_fits_the_year_and_quarters_now_served():
    """The three quarters were recast after the 10-K; the last one is the year
    now served less those."""
    pts = [*_year(300, 420),
           _p("2012-01-01", "2012-12-31", 390, "10-K", "2014-02-08"),
           _p("2012-01-01", "2012-03-31", 90, "10-Q", "2013-04-24"),
           _p("2012-04-01", "2012-06-30", 90, "10-Q", "2013-07-24"),
           _p("2012-07-01", "2012-09-30", 90, "10-Q", "2013-10-24")]
    assert _served("interest_expense", InterestExpense=pts)[Q4] == 120


def test_a_sum_with_such_a_part_fits_them_too():
    qs = lambda v: [_p("2012-01-01", "2012-03-31", v, "10-Q", "2013-04-24"),  # noqa: E731
                    _p("2012-04-01", "2012-06-30", v, "10-Q", "2013-07-24"),
                    _p("2012-07-01", "2012-09-30", v, "10-Q", "2013-10-24")]
    got = _served("depreciation_amortization",
                  Depreciation=_year(286, 386, quarter=100) + qs(95),
                  AmortizationOfIntangibleAssets=_year(172, 234) + qs(55))
    assert got[Q4] == 620 - 3 * 150


def test_a_later_10k_can_be_the_one_that_files_the_year():
    """Goldman's 2023 10-K dates $599M of preferred dividends October to
    December only; the next two give it for the year."""
    pts = [_p("2012-01-01", "2012-09-30", 458, "10-Q", "2012-11-03"),
           _p("2012-10-01", "2012-12-31", 599, "10-K", "2013-02-23"),
           _p("2012-01-01", "2012-12-31", 599, "10-K", "2014-02-27")]
    assert _served("interest_expense", InterestExpense=pts)[Q4] == 141


def test_quarters_of_another_line_do_not_settle_it():
    """TKO's first two quarters of 2023 are its predecessor's, on another tag."""
    other = [_p("2012-01-01", "2012-03-31", 88, "10-Q", "2012-04-24"),
             _p("2012-04-01", "2012-06-30", 82, "10-Q", "2012-07-24")]
    own = [_p("2012-07-01", "2012-09-30", -22, "10-Q", "2012-10-24"), *_year(-22, -35)]
    assert _served("net_income", ProfitLoss=other, NetIncomeLoss=own)[Q4] == -13


def _eps_company(q4_eps, q4_income, three=(-0.49, -0.29, -0.23)):
    def pts(vals, year, last):
        spans = [("2012-01-01", "2012-03-31", "2012-04-24"), ("2012-04-01", "2012-06-30", "2012-07-24"),
                 ("2012-07-01", "2012-09-30", "2012-10-24")]
        return [_p(a, b, v, "10-Q", f) for (a, b, f), v in zip(spans, vals, strict=True)] + [
            _p("2012-01-01", "2012-12-31", year, "10-K", "2013-02-08"),
            _p("2012-10-01", "2012-12-31", last, "10-K", "2013-02-08")]
    m = 1_000_000
    units = {"NetIncomeLoss": ("USD", pts([round(100 * m * e) for e in three], -125 * m, q4_income * m)),
             "EarningsPerShareDiluted": ("USD/shares", pts(three, -1.25, q4_eps)),
             "WeightedAverageNumberOfDilutedSharesOutstanding": ("shares", pts([100 * m] * 3, 100 * m, 100 * m))}
    rows = standardize_company({"cik": 1, "facts": {"us-gaap": {
        t: {"units": {u: p}} for t, (u, p) in units.items()}}})
    return {(r["period_end"], r["period_type"]): r["value"] for r in rows if r["field"] == "eps_diluted"}


def test_the_year_s_eps_is_not_the_last_quarter_s():
    """Borealis's 2024: -$1.25 for the year and for its last quarter."""
    got = _eps_company(-1.25, -24)
    assert got[Q4] == -0.24
    assert got[("2012-12-31", "annual")] == -1.25


def test_an_eps_its_quarter_earned_stands():
    """The others cancel out, so the last quarter's is the year's: American
    Homes' 2017, whose income before preferred dividends says otherwise."""
    got = _eps_company(-1.25, -90, three=(0.6, -0.3, -0.3))
    assert got[Q4] == -1.25


def test_nine_months_of_another_basis_give_no_quarter():
    """Symbotic's 2022 year is the loss since its listing, $6.9M, its nine
    months the whole company's, $72M: no quarter made $65M."""
    pts = [*_year(-72, -7), _p("2012-01-01", "2012-12-31", -7, "10-K", "2014-02-08")]
    assert _served("net_income", NetIncomeLoss=pts)[Q4] == -7


def test_quarters_moved_to_another_tag_still_settle_it():
    """Oracle's quarters were recast under the ASC 606 tag."""
    moved = [_p("2012-01-01", "2012-03-31", 98, "10-Q", "2013-04-24"),
             _p("2012-04-01", "2012-06-30", 99, "10-Q", "2013-07-24"),
             _p("2012-07-01", "2012-09-30", 100, "10-Q", "2013-10-24")]
    assert _served("net_income", ProfitLoss=moved, NetIncomeLoss=_year(290, 420))[Q4] == 123


def test_a_span_from_a_merger_inside_the_third_quarter():
    """TKO dates 2023's loss from its merger, 12 September to December, beside
    nine months to September: the last quarter is the loss after those."""
    own = [_p("2012-01-01", "2012-09-30", -22, "10-Q", "2012-11-07"),
           _p("2012-07-01", "2012-09-30", -22, "10-Q", "2012-11-07"),
           _p("2012-01-01", "2012-12-31", -35, "10-K", "2013-02-27"),
           _p("2012-09-12", "2012-12-31", -35, "10-K", "2013-02-27")]
    before = [_p("2012-01-01", "2012-03-31", 88, "10-Q", "2013-05-08"),
              _p("2012-04-01", "2012-06-30", 82, "10-Q", "2013-08-08")]
    assert _served("net_income", ProfitLoss=before, NetIncomeLoss=own)[Q4] == -13

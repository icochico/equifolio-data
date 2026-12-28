"""Revenue / EBITDA / FCF guidance read from earnings releases.

Every text below is a real release's wording, trimmed to the sentence or table
row the figure sits in.
"""
from datetime import date

import pytest

from src.ingest.company_guidance import (
    FiscalCalendar,
    Period,
    calendar_of,
    extract,
    parse_release,
    period_end,
    plausible,
    select_filings,
)


def rows(text, filed, fye="1231", offset=0, last_q=None, cal=None):
    got, _ = extract(text, filed=date.fromisoformat(filed), fye=fye, fy_offset=offset,
                     last_quarter_revenue=last_q, cal=cal)
    return got


def one(text, filed, **kw):
    got = rows(text, filed, **kw)
    assert len(got) == 1, got
    return got[0]


def test_a_revised_range_keeps_the_range_it_replaces():
    r = one("As a result, the Company is revising its fiscal year 2026 guidance as follows: "
            "• Revenue of approximately $2.9 billion to $3.1 billion with a midpoint of $3.0 "
            "billion compared to the prior guidance range of approximately $3.2 billion to "
            "$3.6 billion with a midpoint of $3.4 billion.", "2026-08-05", fye="0930")
    assert (r["metric"], r["scope"], r["period_end"]) == ("revenue", "year", "2026-09-30")
    assert (r["low"], r["high"]) == (2.9e9, 3.1e9)
    assert (r["prior_low"], r["prior_high"]) == (3.2e9, 3.6e9)


@pytest.mark.parametrize("text, filed, low, high, year", [
    ("2025 Financial Outlook TransMedics is raising the midpoint and narrowing the range of its "
     "full year 2025 revenue guidance to $595 million to $605 million, which represents 36% "
     "growth at the midpoint compared to the company's prior year revenue.", "2025-10-29",
     595e6, 605e6, 2025),
    ("2026 Financial Outlook TransMedics is raising the low end of its full-year 2026 revenue "
     "guidance to a range of $737 million to $757 million. This guidance excludes any revenue "
     "attributable to the recent strategic investment in PAD Aviation.", "2026-08-04",
     737e6, 757e6, 2026),
])
def test_guidance_raised_to_a_range(text, filed, low, high, year):
    r = one(text, filed)
    assert (r["metric"], r["scope"], r["fiscal_year"]) == ("revenue", "year", year)
    assert (r["low"], r["high"]) == (low, high)


def test_a_revenue_rise_to_a_figure_is_a_result():
    assert rows("Total revenue for the third quarter of 2026 was $203.0 million, up 41% "
                "and raised to $203.0 million from $143.8 million.", "2026-11-05") == []


def test_a_tolerance_is_a_range_around_the_midpoint():
    r = one("Outlook NVIDIA's outlook for the third quarter of fiscal 2027 is as follows: "
            "• Revenue is expected to be $108.0 billion, plus or minus 2%.", "2026-08-26",
            fye="0125")
    assert (r["scope"], r["fiscal_year"], r["fiscal_quarter"]) == ("quarter", 2027, 3)
    assert r["period_end"] == "2026-10-31"
    assert (r["low"], r["high"]) == pytest.approx((105.84e9, 110.16e9))


def test_a_tolerance_in_dollars():
    r = one("For the third quarter of 2026, AMD expects revenue to be approximately $13 "
            "billion, plus or minus $300 million.", "2026-08-04")
    assert (r["low"], r["high"]) == (12.7e9, 13.3e9)


def test_table_columns_take_their_periods_from_the_header():
    got = rows("Q3 FY27 Guidance Full Year FY27 Guidance Annual recurring revenue $6,184.4 - "
               "$6,188.4 million $6,603.0 - $6,611.9 million Total revenue $1,523.2 - $1,529.2 "
               "million $5,991.1 - $6,011.1 million Non-GAAP income from operations $372.7",
               "2026-08-26", fye="0131")
    by_scope = {r["scope"]: r for r in got}
    assert by_scope["quarter"]["period_end"] == "2026-10-31"
    assert by_scope["quarter"]["low"] == pytest.approx(1523.2e6)
    assert by_scope["year"]["period_end"] == "2027-01-31"
    assert by_scope["year"]["high"] == pytest.approx(6011.1e6)
    assert all(r["metric"] == "revenue" for r in got)  # ARR is not revenue


def test_prior_and_updated_columns_are_one_period_revised():
    r = [g for g in rows(
        "2025 Financial Outlook Based on performance through the end of the third quarter, the "
        "Company is updating its 2025 guidance. (in millions, except per share data) Prior "
        "Guidance Updated Guidance Total Revenue $5,025 - $5,225 $5,075 - $5,175 Adjusted "
        "EBITDA $2,650 - $2,750 $2,665 - $2,715", "2025-11-04") if g["metric"] == "revenue"][0]
    assert r["period_end"] == "2025-12-31"
    assert (r["low"], r["high"]) == (5075e6, 5175e6)
    assert (r["prior_low"], r["prior_high"]) == (5025e6, 5225e6)


def test_a_growth_rate_is_kept_as_a_rate():
    got = rows("For Q3, net sales are expected to grow 3.0% to 3.75% and adjusted operating "
               "income to grow 2.0% to 4.0%. Net sales for FY27 are expected to grow 4.0% to "
               "5.0% and adjusted operating income to grow 7.0% to 8.5%.", "2026-08-20",
               fye="0131")
    assert [(r["metric"], r["scope"], r["low"], r["high"]) for r in got] == [
        ("revenue_growth", "quarter", 3.0, 3.75), ("revenue_growth", "year", 4.0, 5.0)]


@pytest.mark.parametrize("text, filed", [
    # results, not outlooks
    ("Financial Highlights for Fiscal Quarter Ended June 30, 2026 • Revenue of approximately "
     "$649.8 million, compared to approximately $602.5 million in the same quarter last year.",
     "2026-08-05"),
    ("Walmart Fourth Quarter Highlights • Revenue of $190.7 billion, up 5.6%, or 4.9% (cc)",
     "2026-02-19"),
    ("Q2 2026 Financial Highlights • Revenue: Total revenue was $1.47 billion, a 26% increase",
     "2026-08-26"),
    ("Total revenues of $3,987 million in Q2 2026, representing 24% year-over-year growth",
     "2026-07-22"),
    ("preliminary financial information related to the first quarter ended March 29, 2026: "
     "• Revenue of approximately $970 million to $985 million (+9-11% vs LY)", "2026-04-23"),
    # a base the guidance is measured from, for a period already over
    ("The Company's third quarter fiscal 2027 guidance is based on the following Q3 FY26 "
     "figures: Net sales: $177.8 billion, adjusted operating income: $7.3 billion", "2026-08-20"),
    # a segment, a same-store measure, a multi-year target
    ("FY26 shipbuilding revenue between $9.7 and $9.9 billion; expect shipbuilding operating "
     "margin", "2026-02-05"),
    ("For fiscal 2026, management anticipates the following: Comparable restaurant sales growth "
     "of 1% to 3%", "2026-02-25"),
    ("Increases Intermediate Financial Targets to Sales of $7 Billion and EBITDA Margins of 14%",
     "2026-08-13"),
])
def test_what_is_not_guidance(text, filed):
    assert rows(text, filed, fye="0131" if "Walmart" in text or "Q3 FY26" in text else "1231") == []


def test_the_next_list_heading_is_not_the_figures_period():
    got = rows("Financial Outlook* Today we update our full-year 2025 outlook and provide the "
               "resulting implied performance for Q4: Full-year 2025:* ▪ Revenue of $1.08 to "
               "$1.09 billion ▪ Adjusted EBITDA of $126 - $128 million Implied Fourth-quarter "
               "2025:* ▪ Revenue: $280 - $290 million", "2025-10-30")
    ebitda = [r for r in got if r["metric"] == "adjusted_ebitda"][0]
    assert ebitda["scope"] == "year"


def test_fiscal_years_named_for_the_year_they_start():
    # Target's fiscal 2026 ends January 2027; its XBRL says so (offset -1).
    r = one("Guidance The Company has the following updated expectations for 2026: • Net sales "
            "growth in a range around 4 percent compared with 2025.", "2026-05-20", fye="0131",
            offset=-1)
    assert (r["metric"], r["period_end"], r["low"]) == ("revenue_growth", "2027-01-31", 4.0)


def test_a_year_closing_in_its_first_week_belongs_to_the_month_before():
    p = Period("quarter", 2026, 4, 0)
    assert period_end(p, "0903", date(2026, 6, 24)) == (date(2026, 8, 31), 2026)


def test_a_quarter_without_a_year_is_the_next_one_not_a_year_out():
    assert period_end(Period("quarter", 0, 1, 0), "1231", date(2026, 4, 29)) is None
    assert period_end(Period("quarter", 0, 3, 0), "1231", date(2026, 7, 29)) == \
        (date(2026, 9, 30), 2026)


def _dates(*xs):
    return [date.fromisoformat(x) for x in xs]


#: Fabrinet's filed year and quarter ends: the last Friday of June.
FN_YEARS = _dates("2016-06-24", "2017-06-30", "2018-06-29", "2019-06-28", "2020-06-26",
                  "2021-06-25", "2022-06-24", "2023-06-30", "2024-06-28", "2025-06-27",
                  "2026-06-26")
FN_QUARTERS = _dates("2025-09-26", "2025-12-26", "2026-03-27", "2026-09-25")


def test_a_52_53_week_quarter_ends_on_the_companys_own_date_not_the_month_end():
    # Fabrinet, 2 November 2026. Its December quarter closes on Friday 25
    # December; dated 31 December, the guidance missed the quarter it guides.
    cal = calendar_of(FN_YEARS, FN_QUARTERS)
    assert (cal.month, cal.weekday, cal.nearest) == (6, 4, False)
    r = one("Fabrinet expects second quarter revenue to be in the range of $1.6 billion to "
            "$1.65 billion.", "2026-11-02", fye="0626", last_q=1.4e9, cal=cal)
    assert (r["period_end"], r["fiscal_year"], r["fiscal_quarter"]) == ("2026-12-25", 2027, 2)
    assert period_end(Period("year", 2027, 0, 0), "0626", date(2026, 11, 2), cal=cal) == \
        (date(2027, 6, 25), 2027)


def test_a_year_ending_on_the_weekday_nearest_the_month_end_can_end_in_the_next_month():
    # SanDisk: the Friday nearest 30 June, which in 2026 was 3 July. Its
    # earlier ends fit "last Friday of June" as well; that read 26 June.
    cal = calendar_of(_dates("2023-06-30", "2024-06-28", "2025-06-27"))
    assert (cal.month, cal.nearest) == (6, True)
    assert cal.year_end(2026) == date(2026, 7, 3)
    # Target: the Saturday nearest 31 January, sometimes 1 February.
    target = calendar_of(_dates("2025-02-01", "2026-01-31"))
    assert (target.month, target.nearest, target.year_end(2027)) == (1, True, date(2027, 1, 30))


def test_quarters_keep_the_spacing_the_company_files():
    # Costco: twelve-week quarters and a sixteen-week fourth.
    cal = calendar_of(_dates("2024-09-01", "2025-08-31", "2026-08-30"),
                      _dates("2024-11-24", "2025-02-16", "2025-05-11",
                             "2025-11-23", "2026-02-15", "2026-05-10"))
    assert cal.weeks == (12, 24, 36)
    assert cal.quarter_end(2027, 1) == date(2026, 11, 22)
    # Dolby's 53rd week falls in its first quarter (fiscal 2016, from 25 September 2015).
    dlb = calendar_of(_dates("2014-09-26", "2015-09-25", "2016-09-30", "2017-09-29"),
                      _dates("2016-01-01", "2016-04-01", "2016-07-01",
                             "2016-12-30", "2017-03-31", "2017-06-30"))
    assert (dlb.weeks, dlb.weeks53) == ((13, 26, 39), (14, 27, 40))


def test_month_end_filers_and_changed_years_have_no_weekday_calendar():
    assert calendar_of(_dates("2023-12-31", "2024-12-31", "2025-12-31")) is None
    assert calendar_of([]) is None
    # A 52-week run that moved to December is read from the new end only.
    assert calendar_of(_dates("2023-12-30", "2024-12-28", "2025-12-31")) is None


def test_years_before_the_calendar_was_filed_keep_their_month_end():
    # Read from 2024-2026 only: a company that moved to a weekday calendar in
    # 2024 kept month ends before it, which the calendar cannot speak for.
    cal = calendar_of(_dates("2024-06-28", "2025-06-27", "2026-06-26"))
    assert period_end(Period("quarter", 2023, 2, 0), "0626", date(2022, 11, 7), cal=cal) == \
        (date(2022, 12, 31), 2023)
    assert period_end(Period("quarter", 2024, 2, 0), "0626", date(2023, 11, 6), cal=cal) == \
        (date(2023, 12, 29), 2024)


def test_a_stated_year_end_is_kept_exactly_for_a_52_53_week_filer():
    cal = calendar_of(FN_YEARS)
    p = Period("year", 0, 0, 0, stated=date(2027, 6, 25))
    assert period_end(p, "0626", date(2026, 11, 2), cal=cal) == (date(2027, 6, 25), 2027)
    assert period_end(p, "0626", date(2026, 11, 2)) == (date(2027, 6, 30), 2027)


def test_a_figure_the_wrong_size_for_its_period_is_refused():
    assert plausible("revenue", "quarter", 10e9, last_quarter=1e9) is False
    assert plausible("revenue", "year", 4.2e9, last_quarter=1e9) is True
    assert plausible("revenue", "year", 1.1e9, last_quarter=1e9) is False


def test_evidence_carries_the_printed_numbers():
    got = rows("For the third quarter of 2026, Rocket Lab expects: • Revenue between $250 million "
               "and $265 million. • GAAP Gross Margins between 29% and 31%.", "2026-08-10")
    r = next(x for x in got if x["metric"] == "revenue")
    assert "$250 million" in r["evidence"] and "$265 million" in r["evidence"]
    gm = next(x for x in got if x["metric"] == "gross_margin")
    assert (gm["low"], gm["high"], gm["unit"]) == (29.0, 31.0, "pct")
    assert parse_release("Revenue between $250 million and $265 million.") == []  # no outlook word


FLNC_REVISION = (
    "Fluence Energy, Inc. today announced updated expectations for fiscal year 2026 due "
    "largely to continuing supply chain issues affecting the Company's U.S. production. The "
    "Company is revising its fiscal year 2026 guidance as follows: • Revenue of approximately "
    "$2.4 billion compared to the prior guidance midpoint of approximately $3.0 billion. "
    "• Adjusted EBITDA 1 loss of approximately $200.0 million compared to prior guidance "
    "midpoint of a loss of approximately $10.0 million. “Demand for our products has "
    "remained strong")


def test_a_mid_quarter_revision_reads_figures_that_restate_the_prior_guidance():
    got = {r["metric"]: r for r in rows(FLNC_REVISION, "2026-09-16", fye="0930",
                                         last_q=649.8e6)}
    rev, ebitda = got["revenue"], got["adjusted_ebitda"]
    assert (rev["low"], rev["high"], rev["prior_low"]) == (2.4e9, 2.4e9, 3.0e9)
    assert rev["period_end"] == "2026-09-30"
    # "loss of" is a negative figure, and so is the prior it restates.
    assert (ebitda["low"], ebitda["prior_low"]) == (-200e6, -10e6)
    assert ebitda["basis"] == "non-gaap"


def test_a_lone_figure_without_an_outlook_word_or_a_prior_is_not_guidance():
    assert rows("Fiscal year 2026 highlights: • Revenue of approximately $2.4 billion. "
                "• Adjusted EBITDA loss of approximately $200.0 million.", "2026-09-16",
                fye="0930", last_q=649.8e6) == []


def test_a_result_compared_with_prior_guidance_is_still_a_result():
    # The quarter is over: a figure for it is reported, whatever it is compared to.
    assert rows("Third quarter fiscal 2026: • Revenue of $649.8 million compared to the "
                "prior guidance midpoint of $700.0 million.", "2026-08-05", fye="0930",
                last_q=464.9e6) == []


def test_revenue_is_never_read_as_a_loss():
    got = rows("For fiscal year 2027 the Company expects revenue loss of $100.0 million.",
               "2026-11-20", fye="0930", last_q=649.8e6)
    assert all(r["metric"] != "revenue" or r["low"] > 0 for r in got)


def _index(*filings):
    return {"form": [f[0] for f in filings], "items": [f[1] for f in filings],
            "accessionNumber": [f"a{i}" for i in range(len(filings))],
            "filingDate": [f[2] for f in filings]}


def test_guidance_is_read_from_regulation_fd_filings_as_well_as_results_releases():
    recent = _index(("8-K", "5.02,7.01,9.01", "2026-09-16"),   # the FLNC revision
                    ("8-K", "5.02", "2026-09-01"),
                    ("4", "", "2026-08-20"),
                    ("8-K", "2.02,9.01", "2026-08-05"),
                    ("10-Q", "", "2026-08-05"),
                    ("8-K", "7.01,9.01", "2026-06-01"),
                    ("8-K", "2.02,9.01", "2026-05-06"),
                    ("8-K", "7.01", "2026-03-01"))
    assert [f["filed"] for f in select_filings(recent, limit=2)] == [
        "2026-09-16", "2026-08-05", "2026-06-01", "2026-05-06"]


def test_a_prior_restated_for_the_next_metric_does_not_make_a_result_guidance():
    assert [r for r in rows(
        "Net sales for fiscal 2026 are now expected to be approximately $3.14 billion. This "
        "compares to net sales of $3.18 billion for fiscal 2025. Net income is expected to be "
        "between $122 million and $132 million (previously $112 million to $122 million).",
        "2025-12-09", fye="0131", last_q=988e6) if r["low"] == 3.18e9] == []


from pathlib import Path

AEHR_JULY = (Path(__file__).parent / "fixtures" / "aehr_2026-07-14_ex991.txt").read_text()


def test_aehr_fiscal_2027_outlook_is_one_year_row():
    got, refused = extract(AEHR_JULY, filed=date(2026, 7, 14), fye="0529")
    rev = [r for r in got if r["metric"] == "revenue"]
    assert len(rev) == 1, got
    r = rev[0]
    assert (r["scope"], r["fiscal_year"], r["period_end"]) == ("year", 2027, "2027-06-30")
    assert (r["low"], r["high"]) == (130e6, 150e6)


def test_a_stated_year_end_beats_the_edgar_fiscal_year_end():
    # EDGAR says "1231" for Aehr; the company named the date.
    r = one("Financial Guidance: For the fiscal year ending June 25, 2027, Aehr expects total "
            "company revenue to be between $130 million and $150 million, representing "
            "approximately 160%-200% year-over-year growth.", "2026-07-14", fye="1231")
    assert (r["fiscal_year"], r["period_end"]) == (2027, "2027-06-30")


def test_a_january_year_end_in_its_first_week_closes_the_month_before():
    r = one("For the fiscal year ending February 1, 2027, the Company expects net sales of "
            "$105 billion to $107 billion.", "2026-08-20", fye="0201", offset=-1)
    assert (r["scope"], r["fiscal_year"], r["period_end"]) == ("year", 2026, "2027-01-31")


def test_a_stated_year_end_already_past_is_refused():
    got, refused = extract("For the fiscal year ending May 30, 2025, the Company expects revenue "
                           "of $60 million to $65 million.", filed=date(2026, 7, 14), fye="0529")
    assert got == [] and refused["no_period"] == 1


def test_a_half_year_outlook_is_refused_not_stored_as_a_year():
    # Aehr, 8 January 2026: the second half of fiscal 2026, which ends 29 May 2026.
    got, refused = extract(
        "Financial Guidance: For the second half of fiscal year 2026 that began November 29, "
        "2025 and ends May 29, 2026, Aehr expects revenue between $25 million and $30 million "
        "and non-GAAP net loss per diluted share between $(0.09) and $(0.05).",
        filed=date(2026, 1, 8), fye="0529")
    assert [r for r in got if r["metric"] == "revenue"] == []
    assert refused["half_year"] == 1


def test_h2_shorthand_is_a_half_year():
    got, refused = extract("Outlook: For H2 2026 the Company expects revenue of $400 million to "
                           "$420 million.", filed=date(2026, 8, 1), fye="1231")
    assert got == [] and refused["half_year"] == 1


@pytest.mark.parametrize("text", [
    "For the second-half of fiscal 2026, the Company expects revenue of $25 million to "
    "$30 million.",
    "Second-half fiscal 2026 revenue is expected to be $25 million to $30 million.",
    "For the back half of fiscal 2026, the Company expects revenue of $25 million to "
    "$30 million.",
    "For the front half of fiscal 2027, the Company expects revenue of $25 million to "
    "$30 million.",
    "For 2H26 the Company expects revenue of $25 million to $30 million.",
    "For 1H27 the Company expects revenue of $25 million to $30 million.",
    "For the back half of the fiscal year ending May 29, 2026, the Company expects revenue "
    "of $25 million to $30 million.",
])
def test_hyphenated_back_front_and_compact_halves_are_halves(text):
    got, refused = extract(text, filed=date(2026, 1, 8), fye="0529")
    assert [r for r in got if r["metric"] == "revenue"] == []
    assert refused["half_year"] == 1


def test_a_result_with_representing_under_an_outlook_heading_is_not_guidance():
    # The heading says outlook; the sentence is last quarter's result.
    text = ("Business Outlook and Fourth Quarter Highlights. Fourth quarter revenue of $18.5 "
            "million to $19.0 million, representing 83% growth over the prior year quarter.")
    assert parse_release(text) == []


def test_half_of_a_stated_year_is_refused():
    got, refused = extract("For the second half of the fiscal year ending June 25, 2027, Aehr "
                           "expects revenue between $80 million and $90 million.",
                           filed=date(2026, 7, 14), fye="0529")
    assert [r for r in got if r["metric"] == "revenue"] == []
    assert refused["half_year"] == 1


def test_a_quarter_of_a_stated_year_stays_a_quarter():
    r = one("For the fourth quarter of the fiscal year ending December 31, 2026, the Company "
            "expects revenue of $400 million to $420 million.", "2026-10-20", fye="1231")
    assert (r["scope"], r["fiscal_quarter"], r["period_end"]) == ("quarter", 4, "2026-12-31")


def test_a_stated_year_does_not_replace_a_quarter_with_the_same_figure():
    got = rows("For the first quarter of fiscal 2027, the Company expects revenue of $30 million "
               "to $35 million. For the fiscal year ending June 25, 2027, the Company expects "
               "revenue of $30 million to $35 million.", "2026-07-14", fye="0625")
    assert any(r["scope"] == "quarter" and r["fiscal_quarter"] == 1 for r in got), got


def test_a_stated_year_replaces_a_non_stated_year_of_the_same_figure():
    got = rows("Fiscal 2027 revenue is expected to be $130 million to $150 million. For the "
               "fiscal year ending June 25, 2027, the Company expects revenue of $130 million "
               "to $150 million.", "2026-07-14", fye="0529")
    assert [(r["scope"], r["period_end"]) for r in got] == [("year", "2027-06-30")], got


from src.ingest.company_guidance import fye_of  # noqa: E402


def test_the_fiscal_year_end_comes_from_the_latest_10k_period():
    assert fye_of(date(2026, 5, 29)) == "0529"   # Aehr; EDGAR says "1231"
    assert fye_of(date(2027, 1, 30)) == "0130"


def test_aehr_third_quarter_is_dated_by_its_own_year_end():
    text = ("For the third quarter of fiscal 2026, the Company expects revenue of $10 million "
            "to $12 million.")
    assert one(text, "2025-12-20", fye="0529")["period_end"] == "2026-02-28"


# Fiscal 2027 is more than a year out for a December filer in August, so those two
# sentences are refused as no_period for an unrelated reason; the half_year count is
# what this pins. The fiscal 2026 twin proves the year row is read past "H100".
@pytest.mark.parametrize("text, year", [
    ("For fiscal 2027, the Company expects H100 revenue of $130 million to $150 million.", None),
    ("Fiscal 2027 outlook: H100 and H200 demand; revenue of $130 million to $150 million "
     "is expected.", None),
    ("For fiscal 2026, the Company expects H100 revenue of $130 million to $150 million.", 2026),
])
def test_a_product_name_is_not_a_half_year(text, year):
    got, refused = extract(text, filed=date(2026, 8, 1), fye="1231")
    assert refused["half_year"] == 0, (got, refused)
    if year:
        rev = [r for r in got if r["metric"] == "revenue"]
        assert len(rev) == 1, got
        assert (rev[0]["scope"], rev[0]["fiscal_year"]) == ("year", year)


def test_guidance_to_be_in_a_range_still_reads():
    r = one("Reiterates full year 2026 revenue guidance to be in the range of $727 million to "
            "$757 million", "2026-05-05")
    assert (r["low"], r["high"], r["fiscal_year"]) == (727e6, 757e6, 2026)


def test_figures_listed_respectively_are_not_paired_by_guess():
    assert rows("In August, the Company raised its revenue and Adjusted EBITDA guidance to "
                "$4.630 billion - $4.690 billion and $1.540 billion - $1.560 billion, "
                "respectively.", "2025-11-05") == []


def test_respectively_on_a_rate_after_the_range_keeps_the_range():
    r = one("Second Quarter 2026 Outlook: Net sales in the range of approximately $154 million "
            "to $160 million, translating to an estimated comparable net sales increase of 6% "
            "to 10%, respectively, relative to last year's second quarter", "2026-05-06")
    assert (r["low"], r["high"]) == (154e6, 160e6)


def test_revenue_within_a_range_under_a_quarter_heading():
    """Astera Labs' Q2 2026 release (8-K 0001736297-26-000033)."""
    text = ("Third Quarter of Fiscal 2026 Financial Outlook Based on current business trends and "
            "conditions, Astera Labs estimates the following: GAAP Financial Outlook: • Revenue within "
            "a range of $540 million to $560 million • GAAP gross margin of approximately 72%")
    got = rows(text, "2026-08-04")
    assert [(r["metric"], r["fiscal_quarter"], r["low"], r["high"]) for r in got] == [
        ("revenue", 3, 540e6, 560e6)]


# Vertiv's third-quarter 2026 release (8-K 0001628280-26-067707), abridged:
# a fourth quarter and a full year that both end on 31 December.
VERTIV_Q3 = (
    "Fourth Quarter 2026 Guidance • Expects fourth quarter 2026 net sales of $4,413 million and "
    "organic sales growth of 50%, each at the midpoint of guidance, compared to fourth quarter "
    "2025. Full Year 2026 Guidance • Expects full year 2026 net sales of $14,650 million and "
    "organic sales growth of 38%, each at the midpoint of guidance, compared to full year 2025. "
    "Fourth Quarter 2026 Guidance Net sales $4,313M - $4,513M Organic net sales growth (2) 49% - "
    "51% Adjusted operating margin (2) 25.3% - 26.3% Full Year 2026 Guidance Net sales $14,450M - "
    "$14,850M Organic net sales growth (2) 37% - 39% Adjusted free cash flow (2) $2,600M - $2,800M"
)


def test_a_fourth_quarter_and_its_year_are_both_kept():
    """Both end on 31 December; keyed on the period end alone, the year's
    outlook was taken for a restatement of the quarter's and dropped."""
    got, _ = extract(VERTIV_Q3, filed=date(2026, 10, 28), fye="1231",
                     last_quarter_revenue=4_312_800_000)
    revenue = {(r["scope"], r["low"], r["high"]) for r in got if r["metric"] == "revenue"}
    assert revenue == {("quarter", 4_313_000_000, 4_513_000_000),
                       ("year", 14_450_000_000, 14_850_000_000)}


def test_a_stated_range_replaces_its_own_midpoint():
    """The bullets give the midpoint, the table the range around it."""
    got, _ = extract(VERTIV_Q3, filed=date(2026, 10, 28), fye="1231",
                     last_quarter_revenue=4_312_800_000)
    q4 = [r for r in got if r["metric"] == "revenue" and r["scope"] == "quarter"]
    assert len(q4) == 1 and "$4,313M - $4,513M" in q4[0]["evidence"]


# ── A foreign filer's 6-K, in its own currency ───────────────────────────────

_ASML = ("ASML reports €11.7 billion total net sales and €5.0 billion net income in Q3 2026 "
         "Full-year 2026 total net sales expected to be between €44 billion and €45 billion, with a "
         "gross margin around 56% VELDHOVEN, the Netherlands, October 14, 2026 – Today, ASML has "
         "published its 2026 third-quarter results. • Q3 total net sales of €11.7 billion, gross "
         "margin of 57.5%, net income of €5.0 billion • ASML expects Q4 2026 total net sales between "
         "€14.2 billion and €15.2 billion, and a gross margin around 57% •")


def _eur(code):
    return {"EUR": 1.16}.get(code)


def test_a_euro_outlook_is_checked_as_printed_and_kept_in_dollars():
    rows, refused = extract(_ASML, filed=date(2026, 10, 14), fye="1231",
                            last_quarter_revenue=10.9e9, usd_per=_eur)
    got = {(r["scope"], r["period_end"]): (r["unit"], round(r["low"] / 1e6), round(r["high"] / 1e6))
           for r in rows if r["metric"] == "revenue"}
    assert got == {("quarter", "2026-12-31"): ("usd", 16472, 17632),
                   ("year", "2026-12-31"): ("usd", 51040, 52200)}
    assert "€14.2 billion" in next(r["evidence"] for r in rows if r["scope"] == "quarter")
    assert refused["no_rate"] == 0


def test_a_euro_outlook_with_no_rate_is_refused_not_read_as_dollars():
    rows, refused = extract(_ASML, filed=date(2026, 10, 14), fye="1231", last_quarter_revenue=10.9e9)
    assert [r for r in rows if r["unit"] != "pct"] == [] and refused["no_rate"] == 2


def test_a_euro_quarter_is_sized_in_dollars():
    # €14.2-15.2 billion against a $10.9 billion quarter is plausible only once
    # converted; read as euros against a $1 billion quarter it is not.
    rows, refused = extract(_ASML, filed=date(2026, 10, 14), fye="1231",
                            last_quarter_revenue=1.0e9, usd_per=_eur)
    assert [r for r in rows if r["unit"] != "pct"] == [] and refused["implausible"] == 2


def test_a_margin_outlook_is_read_as_a_percent_beside_the_sales_outlook():
    """ASML guides gross margin with its sales: "Q4 2026 total net sales between
    €14.2 billion and €15.2 billion, and a gross margin around 57%". The
    quarter's 57.5% just reported is a result, not an outlook."""
    rows, _ = extract(_ASML, filed=date(2026, 10, 14), fye="1231", usd_per=_eur)
    gm = sorted((r["scope"], r["low"], r["high"]) for r in rows if r["metric"] == "gross_margin")
    assert gm == [("quarter", 57.0, 57.0), ("year", 56.0, 56.0)]
    assert all(r["unit"] == "pct" for r in rows if r["metric"] == "gross_margin")


def test_a_margin_range_and_its_basis():
    rows, _ = extract("For the fourth quarter of 2026, we expect non-GAAP gross margin of 47.5% to "
                      "48.5%.", filed=date(2026, 11, 5), fye="1231")
    assert [(r["metric"], r["basis"], r["low"], r["high"]) for r in rows] == [
        ("gross_margin", "non-gaap", 47.5, 48.5)]


def test_a_margin_plus_or_minus_basis_points():
    rows, _ = extract("For the fourth quarter of 2026, AMD expects non-GAAP gross margin to be "
                      "approximately 54.5%, plus or minus 50 basis points.",
                      filed=date(2026, 11, 4), fye="1231")
    assert [(r["low"], r["high"]) for r in rows] == [(54.0, 55.0)]


def test_a_reported_margin_is_not_an_outlook():
    rows, _ = extract("Third quarter gross margin was 52.1%, and gross margin dollars rose 9%. "
                      "We expect revenue growth to continue.", filed=date(2026, 11, 4), fye="1231")
    assert [r for r in rows if r["metric"] == "gross_margin"] == []


def test_a_bare_dollar_in_a_canadian_filers_release_is_canadian():
    text = "The Company expects fiscal 2027 revenue of $4.0 billion to $4.2 billion."
    rows, _ = extract(text, filed=date(2026, 11, 5), fye="1231", last_quarter_revenue=0.75e9,
                      dollar="CAD", usd_per=lambda c: {"CAD": 0.72}.get(c))
    assert [(round(r["low"] / 1e6), round(r["high"] / 1e6)) for r in rows] == [(2880, 3024)]


def test_a_us_filers_dollar_needs_no_rate():
    text = "The Company expects fiscal 2027 revenue of $4.0 billion to $4.2 billion."
    rows, _ = extract(text, filed=date(2026, 11, 5), fye="1231", last_quarter_revenue=1.0e9)
    assert [(r["unit"], r["low"], r["high"]) for r in rows] == [("usd", 4.0e9, 4.2e9)]


def test_a_margin_plus_or_minus_a_percent():
    rows, _ = extract("For the fourth quarter of 2026, we anticipate non-GAAP gross margin to be "
                      "25.7%, plus or minus 1%.", filed=date(2026, 11, 4), fye="1231")
    assert [(r["low"], r["high"], r["basis"]) for r in rows] == [(24.7, 26.7, "non-gaap")]


def test_a_margin_in_table_columns_is_not_guessed():
    """"Gross Margin 17.0% 18.0%" may be low and high, GAAP and non-GAAP, or
    two quarters: the row alone does not say which."""
    rows, _ = extract("Q4 2026 Guidance Ranges Revenue $625 million $650 million Gross Margin "
                      "17.0% 18.0% Adjusted EBITDA (1) $80 million $90 million",
                      filed=date(2026, 11, 4), fye="1231", last_quarter_revenue=600e6)
    assert [r for r in rows if r["metric"] == "gross_margin"] == []


def test_a_bracketed_basis_is_the_margins_own():
    rows, _ = extract("For the fourth quarter of 2026 we expect: • Adjusted (non-GAAP) gross margin "
                      "between 44% and 45%", filed=date(2026, 11, 4), fye="1231")
    assert [r["basis"] for r in rows] == ["non-gaap"]


@pytest.mark.parametrize(("text", "filed", "low", "high"), [
    # IonQ, three quarters running; Quantinuum, its first two as a public company.
    ("2026 Financial Guidance ● For the full year 2026, IonQ is raising its revenue guidance to "
     "between $505 million and $515 million. For the full year, IonQ expects strong growth of 110% "
     "year-on-year in its quantum computing revenue", "2026-11-05", 505e6, 515e6),
    ("2026 Financial Outlook ● For the full year 2026, IonQ is raising its revenue expectations to "
     "between $280 million and $290 million. For the full year, IonQ continues to expect strong "
     "organic growth of 100% year-on-year", "2026-08-05", 280e6, 290e6),
    ("Financial Outlook • Raising full-year 2026 revenue outlook to $31 to $34 million, up from $28 "
     "to $32 million previously. Third Quarter 2026 Conference Call", "2026-11-05", 31e6, 34e6),
    ("Financial Outlook • Establishing first formal guidance as a public company, with 2026 revenue "
     "expected to be in the range of $28 to $32 million. Second Quarter 2026 Conference Call",
     "2026-08-11", 28e6, 32e6),
])
def test_a_raised_or_first_outlook_is_read(text, filed, low, high):
    r = one(text, filed)
    assert (r["metric"], r["scope"], r["period_end"]) == ("revenue", "year", "2026-12-31")
    assert (r["low"], r["high"]) == (low, high)


def test_a_result_up_from_a_year_ago_is_still_a_result():
    assert rows("Outlook • Full year 2026 revenue of $31 to $34 million, up from $28 million a year "
                "ago.", "2026-11-05") == []


def test_hyphenated_period_headers_date_their_columns():
    got = rows("Guidance for Q4-2026, FY-2026 and FY-2027 Guidance Range Q4-2026 FY-2026 FY-2027 "
               "Revenue $ 42.0 M – 44.0 M $ 162.0 M – 164.0 M $ 183.0 M – 187.0 M", "2026-10-29")
    assert [(r["scope"], r["fiscal_year"], r["low"]) for r in got] == [
        ("quarter", 2026, 42e6), ("year", 2026, 162e6), ("year", 2027, 183e6)]


def test_a_year_first_filed_in_a_later_prospectus_does_not_name_the_fiscal_year():
    """The offset query reads only years filed soon after they ended."""
    seen = []

    class Ch:
        def query(self, sql, parameters=None):
            seen.append(sql)
            return type("R", (), {"result_rows": [("TGT", -1)]})()

    from src.ingest.company_guidance import fiscal_year_offsets

    assert fiscal_year_offsets(Ch(), ["TGT", "QNT"]) == {"TGT": -1}
    assert "filed <= period_end + 135" in seen[0]


def test_talens_table_in_millions_of_dollars_is_read_by_year():
    """Talen's 3 November 2026 release. Its heading is "(Millions of Dollars)",
    which was not read as a unit, so it had no guidance after 2024."""
    got = rows("Reaffirming 2026 Guidance and Introducing 2027 Guidance (Millions of Dollars) 2026E 2027E "
               "Adjusted EBITDA $2,050 - $2,200 $2,500 - $2,850 Adjusted Free Cash Flow $1,225 - $1,325 "
               "$1,500 - $1,750 Upsize of SRP and ASR", "2026-11-03")
    assert {(r["metric"], r["fiscal_year"], r["low"], r["high"]) for r in got} == {
        ("adjusted_ebitda", 2026, 2050e6, 2200e6), ("adjusted_ebitda", 2027, 2500e6, 2850e6),
        ("free_cash_flow", 2026, 1225e6, 1325e6), ("free_cash_flow", 2027, 1500e6, 1750e6)}


def test_two_metrics_and_two_ranges_respectively():
    """The year is the one before the first metric, not the title's."""
    got = rows("Talen Reaffirms 2026 Guidance, and Introduces 2027 Guidance ▪ Reaffirming 2026 Adjusted EBITDA and "
               "Adjusted Free Cash Flow guidance ranges to $2,050 million - $2,200 million and $1,225 million - "
               "$1,325 million, respectively.", "2026-11-03")
    assert {(r["metric"], r["fiscal_year"], r["low"], r["high"]) for r in got} == {
        ("adjusted_ebitda", 2026, 2050e6, 2200e6), ("free_cash_flow", 2026, 1225e6, 1325e6)}


def test_guidance_retold_from_an_earlier_month_is_not_this_releases():
    assert rows("Full Year 2025 Guidance In May, the Company issued revenue and Adjusted EBITDA guidance of "
                "$4.490 billion - $4.560 billion and $1.490 billion - $1.530 billion, respectively, for the "
                "full year 2025.", "2025-11-05") == []


def test_a_lone_figure_under_a_statement_in_millions_of_dollars_is_a_result():
    assert rows("2026 Outlook (Millions of dollars) Cash provided by (used in) operating activities $ (827) "
                "Free cash flow $ (896) $ (793) ~$300", "2026-08-05") == []


def test_a_column_marked_as_an_estimate_names_its_year():
    """Talen's November 2024 release: the title names 2025 last, above the 2024 table."""
    got = rows("Raising and Narrowing 2024 Guidance; Reaffirming 2025 Guidance (Millions of Dollars) Range 2024E "
               "Adjusted EBITDA $750 – $780 2024E Adjusted Free Cash Flow $265 – $285 (Millions of Dollars) Range "
               "2025E Adjusted EBITDA $925 – $1,175 2025E Adjusted Free Cash Flow $395 – $595 Talen is raising",
               "2024-11-14")
    assert {(r["metric"], r["fiscal_year"], r["low"], r["high"]) for r in got} == {
        ("adjusted_ebitda", 2024, 750e6, 780e6), ("adjusted_ebitda", 2025, 925e6, 1175e6),
        ("free_cash_flow", 2024, 265e6, 285e6), ("free_cash_flow", 2025, 395e6, 595e6)}


def test_the_column_year_holds_for_the_rows_below_it():
    got = rows("Affirming and Narrowing 2025 Guidance; 2026 Outlook Unchanged (Millions of Dollars) 2025E Adjusted "
               "EBITDA $975 - $1,125 Adjusted Free Cash Flow $450 - $540 Susquehanna Refueling Outage", "2025-05-08")
    assert {(r["metric"], r["fiscal_year"], r["low"], r["high"]) for r in got} == {
        ("adjusted_ebitda", 2025, 975e6, 1125e6), ("free_cash_flow", 2025, 450e6, 540e6)}

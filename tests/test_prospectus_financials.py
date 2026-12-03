"""The financial statements in an IPO prospectus, read from its HTML."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from src.transform.prospectus_financials import (
    Fact, columns, facts, periods, rows_for, scale, statement_kind, validate, ytd_flows,
)


def table(title: str, header: list[list[str]], lines: list[list[str]]) -> str:
    def tr(cells):
        return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"
    return f"<p>{title}</p><table>{''.join(tr(r) for r in header + lines)}</table>"


SPACEX = (
    table("F-5 Table of Contents Space Exploration Technologies Corp. Consolidated Statements of "
          "Operations (in millions, except per share data)",
          [["", "Year Ended December 31,"], ["", "2025", "2024", "2023"]],
          [["Revenue ..........", "$", "18,674", "$", "14,015", "$", "10,387"],
           ["Costs and expenses"],
           ["Cost of revenue ....", "9,451", "7,996", "6,110"],
           ["Interest expense (related party of $66, $-, and $- for December 31, 2025, 2024, and "
            "2023, respectively)", "(1,945", ")", "(1,580", ")", "(1,693", ")"],
           ["Net income (loss) ....", "$", "(4,937", ")", "$", "791", "$", "(4,628", ")"]])
    + table("F-8 Space Exploration Technologies Corp. Consolidated Statements of Cash Flows (in millions)",
            [["", "Year Ended December 31,"], ["", "2025", "2024", "2023"]],
            [["Net cash provided by operating activities", "6,785", "5,776", "4,520"],
             ["Purchases of property, plant, and equipment (related party of $666, $171, and $11)",
              "(20,737", ")", "(11,163", ")", "(4,415", ")"]])
    + table("F-63 Space Exploration Technologies Corp. Consolidated Balance Sheets (in millions, except "
            "per share data) (unaudited)",
            [["", "March 31, 2026", "December 31, 2025"]],
            [["Cash and cash equivalents", "$15,852", "$24,747"], ["Total assets", "102,094", "92,079"]])
    + table("F-64 Space Exploration Technologies Corp. Consolidated Statements of Operations (in "
            "millions, except per share data) (unaudited)",
            [["", "Three Months Ended March 31,"], ["", "2026", "2025"]],
            [["Revenue", "$4,694", "$4,067"], ["Net loss", "$(4,276)", "$(528)"]]))


def test_the_statements_are_read_in_their_own_units_and_signs():
    p = periods(SPACEX)
    fy = p[(date(2025, 12, 31), 12)]
    assert fy["revenue"] == 18_674e6 and fy["net_income"] == -4_937e6
    assert fy["operating_cash_flow"] == 6_785e6
    # An outflow and an expense are held positive, as financials_std holds them.
    assert fy["capex"] == 20_737e6 and fy["interest_expense"] == 1_945e6
    assert p[(date(2026, 3, 31), 3)]["revenue"] == 4_694e6
    assert p[(date(2026, 3, 31), 0)]["cash_and_equivalents"] == 15_852e6
    assert p[(date(2025, 12, 31), 0)]["total_assets"] == 92_079e6


def test_a_summary_table_is_not_a_statement():
    assert statement_kind("Statement of Cash Flows Data:") is None
    assert statement_kind("the following table sets forth our consolidated statements of "
                          "operations data for the periods indicated:") is None
    assert statement_kind("as presented in the consolidated statements of cash flows , are as follows :") is None
    assert statement_kind("Consolidated Statements of Comprehensive Income (Loss) (in millions)") is None
    assert statement_kind("Advasa Holdings, Inc. Consolidated Statements of Operations For the Fiscal "
                          "Years Ended March 31, 2026 and 2025 (in thousands, except share data)") == "income"
    assert statement_kind("Shoulder Innovations, Inc. Condensed Balance Sheets (Unaudited) "
                          "(in thousands)") == "balance"


def test_two_spans_split_their_years():
    cols = columns([["Three Months Ended March 31,", "Year Ended December 31,"],
                    ["2026", "2025", "2025", "2024", "2023"]], "income")
    assert [(c.end, c.months) for c in cols] == [
        (date(2026, 3, 31), 3), (date(2025, 3, 31), 3),
        (date(2025, 12, 31), 12), (date(2024, 12, 31), 12), (date(2023, 12, 31), 12)]
    # Oldest first, as HeartFlow prints them; and the words run together.
    cols = columns([["Year EndedDecember 31,", "Three Months Ended March 31,"],
                    ["2023", "2024", "2024", "2025"]], "income")
    assert [(c.end, c.months) for c in cols] == [
        (date(2023, 12, 31), 12), (date(2024, 12, 31), 12), (date(2024, 3, 31), 3), (date(2025, 3, 31), 3)]


def test_a_period_in_the_title_dates_a_header_of_years():
    cols = columns([["2025", "2024"]], "income",
                   "Statements of Operations (Unaudited) For the three months ended March 31, 2025 and 2024")
    assert [(c.end, c.months) for c in cols] == [(date(2025, 3, 31), 3), (date(2024, 3, 31), 3)]


def test_each_column_may_name_its_own_period():
    cols = columns([["Note", "6 months ended 31-Dec-25 (unaudited)", "6 months ended 31-Dec-24 (unaudited)",
                     "Year ended 30-Jun-25 (audited)"]], "cashflow")
    assert [(c.end, c.months) for c in cols] == [
        (date(2025, 12, 31), 6), (date(2024, 12, 31), 6), (date(2025, 6, 30), 12)]


def test_an_inception_column_is_kept_in_place_but_not_read():
    cols = columns([["Period from May 8, 2024 (inception) to December 31, 2024",
                     "Year Ended December 31, 2025"]], "income")
    assert [c.months for c in cols] == [None, 12] and cols[1].end == date(2025, 12, 31)


def test_pro_forma_and_foreign_currency_columns_are_not_read():
    assert columns([["Historical", "Adjustments", "Pro Forma"]], "income") is None
    assert columns([["Year ended December 31,"], ["2023", "2023", "2022"], ["US$", "HK$", "HK$"]],
                   "income") is None
    # US$ is no Singapore dollar.
    assert columns([["Year ended December 31,"], ["2024", "2023"]], "income",
                   "Statements of Operations (In US$ thousands)") is not None


def test_the_units_come_from_the_title_or_the_header():
    assert scale("Consolidated Balance Sheets (in millions, except per share data)") == 1e6
    assert scale("(Dollar amounts in thousands, except per share amounts)") == 1e3
    assert scale("Amounts in USD millions, except share and per share amounts") == 1e6
    assert scale("(In US$ thousands)") == 1e3
    assert scale("US$'000") == 1e3


def test_a_note_column_and_zero_width_cells_are_not_amounts():
    doc = table("Consolidated Balance Sheets (in thousands)",
                [["​", "Notes", "June 30, 2025", "December 31, 2024"]],
                [["Goodwill", "15", "62,182", "61,475"], ["​Total assets", "​", "1,000", "900"]])
    p = periods(doc)
    assert p[(date(2025, 6, 30), 0)]["total_assets"] == 1_000e3


def test_a_parent_companys_own_statements_are_not_the_groups():
    doc = table("Consolidated Statements of Operations (in thousands)",
                [["Year Ended December 31,"], ["2025", "2024"]],
                [["Equity in gain (loss) of subsidiaries", "(5)", "3"], ["Net loss", "(7)", "(2)"]])
    assert facts(doc) == []


def test_a_statement_that_disagrees_with_the_10q_is_someone_elses():
    """An acquiree's statements in the same prospectus: their figures, not the
    filer's. One wrong line in a statement that otherwise agrees is dropped
    alone; a statement with nothing to check against is kept."""
    q1 = date(2025, 3, 31)
    found = [Fact(0, q1, 3, "revenue", 4067e6), Fact(0, q1, 3, "net_income", -528e6),
             Fact(0, q1, 3, "operating_income", 99e6),
             Fact(1, q1, 3, "revenue", 125e6), Fact(1, q1, 3, "net_income", -96e6),
             Fact(2, date(2025, 12, 31), 12, "revenue", 18674e6)]
    filed = {(q1, 3, "revenue"): 4067e6, (q1, 3, "net_income"): -528e6, (q1, 3, "operating_income"): 27e6}
    kept = {(x.statement, x.field) for x in validate(found, filed)}
    assert kept == {(0, "revenue"), (0, "net_income"), (2, "revenue")}


def test_net_income_is_read_the_way_the_filer_tags_it():
    q1 = date(2025, 3, 31)
    found = [Fact(0, q1, 3, "net_income", -100.0e6), Fact(0, q1, 3, "net_income_parent", -80.0e6),
             Fact(0, q1, 3, "revenue", 500e6)]
    attributable = validate(found, {(q1, 3, "net_income"): -80e6, (q1, 3, "revenue"): 500e6})
    assert [x.value for x in attributable if x.field == "net_income"] == [-80e6]
    consolidated = validate(found, {(q1, 3, "net_income"): -100e6})
    assert [x.value for x in consolidated if x.field == "net_income"] == [-100e6]
    assert not [x for x in consolidated if x.field == "net_income_parent"]


def _fact(start, end, val, filed, form="10-Q"):
    return {"start": start, "end": end, "val": val, "filed": filed, "form": form}


def test_the_10q_year_to_date_flows_after_the_ipo_are_kept():
    cf = {"facts": {"us-gaap": {
        "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
            _fact("2025-01-01", "2025-06-30", 351e6, "2026-08-04"),
            _fact("2026-01-01", "2026-06-30", 3466e6, "2026-08-04"),
            _fact("2026-04-01", "2026-06-30", 999e6, "2026-08-04"),      # a quarter: financials_std has those
            _fact("2024-01-01", "2024-12-31", 5776e6, "2026-06-01", "S-1")]}},
        "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [
            _fact("2026-01-01", "2026-06-30", 28476e6, "2026-08-04")]}}}}}
    gmap = [{"field": "operating_cash_flow", "tags": ["NetCashProvidedByUsedInOperatingActivities"]},
            {"field": "capex", "sign": "abs", "tags": ["PaymentsToAcquirePropertyPlantAndEquipment"]}]
    got = {(r["end"], r["months"], r["field"]): r["value"] for r in ytd_flows(cf, gmap, date(2026, 6, 12))}
    assert got == {(date(2025, 6, 30), 6, "operating_cash_flow"): 351e6,
                   (date(2026, 6, 30), 6, "operating_cash_flow"): 3466e6,
                   (date(2026, 6, 30), 6, "capex"): 28476e6}


def test_rows_carry_the_prospectus_date_as_when_they_were_known():
    listing = {"ipo_date": date(2026, 6, 12), "accession": "0001628280-26-042639"}
    ytd = [{"end": date(2026, 6, 30), "months": 6, "field": "operating_cash_flow", "value": 3466e6,
            "filed": date(2026, 8, 4)}]
    rows = rows_for("SPCX", 1181412, listing, SPACEX, {}, ytd)
    fy = next(r for r in rows if r["field"] == "revenue" and r["period_type"] == "annual"
              and r["period_end"] == date(2025, 12, 31))
    assert fy["first_filed"] == date(2026, 6, 12) and fy["source"] == "424B4"
    q = next(r for r in rows if r["source"] == "10-Q")
    assert (q["period_type"], q["first_filed"]) == ("ytd6", date(2026, 8, 4))
    assert {r["period_type"] for r in rows} == {"annual", "quarterly", "instant", "ytd6"}


def test_a_balance_sheet_with_two_dates_over_three_years():
    """Anthropic's 424B4: "As of December 31," over 2024 and 2025 beside "As
    of September 30," over 2026. The interim date takes the latest year."""
    cols = columns([["As of December 31,", "As of September 30,"], ["2024", "2025", "2026"],
                    ["(unaudited)"]], "balance")
    assert [c.end for c in cols] == [date(2024, 12, 31), date(2025, 12, 31), date(2026, 9, 30)]
    cols = columns([["As of September 30,", "As of December 31,"], ["2026", "2025", "2024"]], "balance")
    assert [c.end for c in cols] == [date(2026, 9, 30), date(2025, 12, 31), date(2024, 12, 31)]
    # Years that do not say which date they sit under stay unread.
    assert columns([["As of December 31,", "As of September 30,"], ["2024", "2026", "2025"]],
                   "balance") is None


def test_the_shares_outstanding_after_the_offering():
    """With no 10-Q there is no cover page: the prospectus's own count after the
    offering is the share count. Anthropic's statements carried only a
    pre-IPO weighted average of 2.08B, a sixth of the 13.2B in issue."""
    from src.transform.prospectus_financials import shares_after_offering

    ant = ("<p>Class A common stock to be outstanding after this offering and the concurrent private "
           "placement 7,583,103,996 shares (or 7,730,103,996 shares if the underwriters exercise their "
           "option to purchase additional shares of our Class A common stock in full)</p><p>Class N common "
           "stock to be outstanding after this offering and the concurrent private placement 5,636,538,278 "
           "shares</p><p>Class T common stock to be outstanding after this offering and the concurrent "
           "private placement 1 share</p><p>Class A, Class N, Class T, Class E, and Class F common stock to "
           "be outstanding after this offering and the concurrent private placement 13,219,642,276 shares "
           "(or 13,366,642,276 shares if the underwriters exercise their option)</p>")
    assert shares_after_offering(ant) == 13_219_642_276
    # Two classes and no total line: the classes add up.
    dual = ("Class A common stock to be outstanding after this offering 40,000,000 shares. "
            "Class B common stock to be outstanding after this offering 60,000,000 shares.")
    assert shares_after_offering(dual) == 100_000_000
    one = "Common stock to be outstanding after this offering 25,500,000 shares (or 26,000,000 shares if)"
    assert shares_after_offering(one) == 25_500_000
    assert shares_after_offering("<p>No offering summary here.</p>") is None


def test_counts_that_are_not_the_shares_after_the_offering_are_skipped():
    from src.transform.prospectus_financials import shares_after_offering

    # The base a summary is "based on", and what it excludes, are other counts.
    assert shares_after_offering("The number of shares of our Class A and Class B common stock that will be "
                                 "outstanding after this offering is based on 6,824,641,355 shares") is None
    assert shares_after_offering("Class A common stock that will be outstanding after this offering "
                                 "excludes (i) the 3,700,714 shares") is None
    # A generic label over the classes (Arxis): they add up.
    assert shares_after_offering(
        "Common stock to be outstanding immediately after this offering Class A common stock: 63,653,980 "
        "shares (or 66,153,980 shares if the underwriters exercise their option in full) Class B common "
        "stock: 367,067,903 shares Use of proceeds") == 63_653_980 + 367_067_903


def _table(title, rows):
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<p>{title}</p><table>{body}</table>"


def test_the_balance_as_adjusted_for_the_offering():
    """Anthropic: $130.5B of convertible notes, $109.7B of which stay after the
    IPO, and $104.8B of proceeds. The September balance sheet alone gave the
    model neither; the capitalization table's as-adjusted column gives both."""
    from src.transform.prospectus_financials import as_adjusted

    cap = _table("Capitalization", [
        ["", "As of September 30, 2026", "", ""],
        ["", "Actual", "ProForma", "ProForma AsAdjusted"],
        ["(in millions, except share and per share amounts)", "", "", ""],
        ["Cash, cash equivalents, and short-term investments", "$131,845", "$131,845", "$232,351"],
        ["Convertible notes payable", "$130,502", "$109,742", "$109,742"],
        ["Total stockholders’ equity (deficit)", "(149,873)", "24,116", "128,887"],
        ["Total capitalization", "$138,139", "$133,858", "$238,629"],
    ])
    summary = _table("Consolidated Balance Sheet Data", [
        ["", "As of September 30, 2026", "", ""],
        ["(in millions)", "Actual", "Pro Forma(1)", "Pro Forma As Adjusted(2)"],
        ["Total assets", "$154,320", "$154,320", "$254,800"],
        ["Total liabilities", "$146,683", "$130,204", "$125,913"],
    ])
    # The September statement split the combined line: cash 95,562, investments 36,283.
    last = {"cash_and_equivalents": 95_562e6, "short_term_investments": 36_283e6}
    got = as_adjusted(cap + summary, last)
    assert got == {"cash_and_equivalents": 196_068e6, "short_term_investments": 36_283e6,
                   "debt_noncurrent": 109_742e6, "stockholders_equity": 128_887e6,
                   "total_assets": 254_800e6, "total_liabilities": 125_913e6}
    # No as-adjusted column, nothing.
    assert as_adjusted(_table("Balance", [["", "Actual"], ["Total assets", "$1"]]), last) == {}


def test_investments_and_convertible_notes_are_balance_lines():
    from src.transform.prospectus_financials import LINES

    import re
    bal = dict((f, re.compile(p, re.I)) for f, p in LINES["balance"])
    assert bal["short_term_investments"].search("short-term investments")
    assert bal["debt_noncurrent"].search("convertible notes payable")
    assert bal["debt_current"].search("convertible notes payable, current")


def test_an_as_adjusted_table_is_checked_against_its_actual_column():
    """A summary titled without units, in thousands: its Actual column against
    the statement says so. Read as dollars it made $1.8B of assets $2M."""
    from src.transform.prospectus_financials import as_adjusted

    t = _table("Balance Sheet Data", [
        ["", "Actual", "As Adjusted"],
        ["Total assets", "1,844,000", "2,100,000"],
        ["Total stockholders' equity", "900,000", "1,156,000"],
    ])
    last = {"total_assets": 1_844e6, "stockholders_equity": 900e6}
    assert as_adjusted(t, last) == {"total_assets": 2_100e6, "stockholders_equity": 1_156e6}
    # Nothing to check it by and no units stated: not read.
    assert as_adjusted(t, {}) == {}


# ── the quarterly results table in the MD&A ──────────────────────────────────

ANT_QUARTERS = Path(__file__).parent / "fixtures" / "ant_quarterly_results.html"
ANT_LISTING = {"ipo_date": date(2026, 11, 20), "accession": "0001628280-26-074944"}
ANT_REVENUE = {date(2025, 3, 31): 376, date(2025, 6, 30): 787, date(2025, 9, 30): 1382,
               date(2025, 12, 31): 2040, date(2026, 3, 31): 4731, date(2026, 6, 30): 11555,
               date(2026, 9, 30): 16956}
ANT_OPERATING = {date(2025, 3, 31): -935, date(2025, 6, 30): -1200, date(2025, 9, 30): -3089,
                 date(2025, 12, 31): -2836, date(2026, 3, 31): -1667, date(2026, 6, 30): 974,
                 date(2026, 9, 30): -567}


def ant_fpages(fy_revenue="4,585", nine_2025="2,545", nine_2026="33,242"):
    """The F-pages' figures for the years and nine-month periods, as filed."""
    return (table("F-4 Anthropic, PBC Consolidated Statements of Operations (in millions)",
                  [["", "Year Ended December 31,"], ["", "2025", "2024"]],
                  [["Revenue", fy_revenue, "386"], ["Net loss", "$(41,965)", "$(8,309)"]])
            + table("F-60 Anthropic, PBC Consolidated Statements of Operations (in millions) "
                  "(unaudited)",
                    [["", "Nine Months Ended September 30,"], ["", "2026", "2025"]],
                    [["Revenue", nine_2026, nine_2025], ["Net loss", "$(104,039)", "$(25,107)"]]))


def ant_rows(fpages):
    doc = ANT_QUARTERS.read_text() + fpages
    return [r for r in rows_for("ANT", 2130357, ANT_LISTING, doc, {}, [])
            if r["source"] == "424B4 quarterly"]


def test_the_quarterly_table_gives_single_quarters():
    """Anthropic's F-pages give years and nine months, never a quarter. The
    MD&A's quarterly table gives seven, and a trailing year needs four."""
    rows = ant_rows(ant_fpages())
    rev = {r["period_end"]: r["value"] for r in rows if r["field"] == "revenue"}
    assert rev == {k: v * 1e6 for k, v in ANT_REVENUE.items()}
    op = {r["period_end"]: r["value"] for r in rows if r["field"] == "operating_income"}
    assert op == {k: v * 1e6 for k, v in ANT_OPERATING.items()}
    r = next(r for r in rows if r["field"] == "revenue")
    assert (r["months"], r["period_type"]) == (3, "quarterly")
    assert r["accession"] == ANT_LISTING["accession"]
    assert r["filed"] == r["first_filed"] == ANT_LISTING["ipo_date"]
    q1 = {x["field"]: x["value"] for x in rows if x["period_end"] == date(2025, 3, 31)}
    assert q1["net_income"] == -6_592e6 and q1["pretax_income"] == -6_585e6
    assert q1["income_tax_expense"] == 7e6
    # The percentage-of-revenue and adjusted tables are not statements.
    assert len(rows) == 7 * 5


def test_a_quarterly_table_that_does_not_sum_to_the_year_is_dropped(caplog):
    """The prospectus's year says 4,585; four quarters of 4,585 plus 100 are
    not that year, so no quarter of the table is trusted."""
    import logging

    with caplog.at_level(logging.WARNING):
        assert ant_rows(ant_fpages(fy_revenue="4,685")) == []
    assert "quarterly" in caplog.text and "2025-12-31" in caplog.text
    # The nine months of 2026 are as checked as a year is.
    assert ant_rows(ant_fpages(nine_2026="33,942")) == []
    # A year inside half a percent is rounding.
    assert ant_rows(ant_fpages(fy_revenue="4,600"))


def test_without_an_fpage_counterpart_the_table_is_kept():
    """A year with no F-page of its own is not checked."""
    assert len(ant_rows("")) == 7 * 5


def test_the_fpage_three_month_value_wins_over_the_quarterly_table():
    f = table("F-64 Anthropic, PBC Consolidated Statements of Operations (in millions) (unaudited)",
              [["", "Three Months Ended March 31,"], ["", "2026", "2025"]],
              [["Revenue", "$4,700", "$376"]])
    rows = [r for r in rows_for("ANT", 2130357, ANT_LISTING, ANT_QUARTERS.read_text() + f, {}, [])
            if r["field"] == "revenue" and r["months"] == 3]
    by_end = {r["period_end"]: r for r in rows}
    q1 = by_end[date(2026, 3, 31)]
    assert q1["value"] == 4_700e6 and q1["source"] == "424B4"
    # Beside it the table still gives the quarters the F-pages do not.
    assert by_end[date(2026, 6, 30)]["source"] == "424B4 quarterly"
    assert len(rows) == 7 and len({r["period_end"] for r in rows}) == 7


# ── the quarterly table: units, fiscal years, percent rows, parent income ────

def quarter_table(ends, rows, title="Quarterly Results of Operations (unaudited, in thousands)",
                  header="Three Months Ended"):
    head = [["", header], [""] + ends]
    return table(title, head, rows)


def fy_table(label, ends_header, rows, title="F-4 Example Corp. Consolidated Statements of Operations "
                                              "(in thousands)"):
    return table(title, [["", label], [""] + ends_header], rows)


DEC = ["March 31, 2025", "June 30, 2025", "September 30, 2025", "December 31, 2025"]


def quarterly_of(doc):
    return {(r["period_end"], r["field"]): r["value"]
            for r in rows_for("EX", 1, ANT_LISTING, doc, {}, []) if r["source"] == "424B4 quarterly"}


def test_a_table_in_thousands_is_scaled_and_an_unaudited_parenthetical_is_read():
    doc = quarter_table(DEC, [["Revenue", "$10,000", "12,000", "14,000", "16,000"],
                              ["Net loss", "(1,000)", "(2,000)", "(3,000)", "(4,000)"]])
    got = quarterly_of(doc)
    assert got[(date(2025, 3, 31), "revenue")] == 10_000e3
    assert got[(date(2025, 12, 31), "net_income")] == -4_000e3


def test_a_net_income_sum_that_disagrees_drops_the_table():
    doc = quarter_table(DEC, [["Revenue", "10,000", "12,000", "14,000", "16,000"],
                              ["Net loss", "(1,000)", "(2,000)", "(3,000)", "(4,000)"]])
    year = fy_table("Year Ended December 31,", ["2025", "2024"],
                    [["Revenue", "52,000", "40,000"], ["Net loss", "(10,000)", "(9,000)"]])
    assert quarterly_of(doc + year)
    bad = fy_table("Year Ended December 31,", ["2025", "2024"],
                   [["Revenue", "52,000", "40,000"], ["Net loss", "(12,000)", "(9,000)"]])
    assert quarterly_of(doc + bad) == {}


def test_a_january_year_end_is_checked_against_its_quarters():
    ends = ["April 30, 2025", "July 31, 2025", "October 31, 2025", "January 31, 2026"]
    doc = quarter_table(ends, [["Revenue", "10,000", "12,000", "14,000", "16,000"]])
    good = fy_table("Year Ended January 31,", ["2026", "2025"], [["Revenue", "52,000", "40,000"]])
    bad = fy_table("Year Ended January 31,", ["2026", "2025"], [["Revenue", "62,000", "40,000"]])
    assert quarterly_of(doc + good) and quarterly_of(doc + bad) == {}


def test_a_52_week_year_is_checked_against_its_quarters():
    ends = ["March 29, 2025", "June 28, 2025", "September 27, 2025", "January 3, 2026"]
    doc = quarter_table(ends, [["Revenue", "10,000", "12,000", "14,000", "16,000"]])
    bad = fy_table("Fiscal Year Ended January 3,", ["2026"], [["Revenue", "62,000"]])
    assert quarterly_of(doc + bad) == {}
    good = fy_table("Fiscal Year Ended January 3,", ["2026"], [["Revenue", "52,000"]])
    assert quarterly_of(doc + good)


def test_percent_rows_are_not_dollar_amounts():
    doc = quarter_table(DEC, [["Revenue", "10,000", "12,000", "14,000", "16,000"],
                              ["Gross margin", "72%", "70%", "71%", "73%"],
                              ["Research and development", "12 %", "11 %", "10 %", "9 %"]])
    got = quarterly_of(doc)
    assert ("gross_profit" not in {f for _, f in got}) and "research_and_development" not in {
        f for _, f in got}
    assert got[(date(2025, 3, 31), "revenue")] == 10_000e3
    # A label that says it is a ratio is skipped even when its cells carry no sign.
    doc = quarter_table(DEC, [["Revenue", "10,000", "12,000", "14,000", "16,000"],
                              ["Gross margin", "72", "70", "71", "73"]])
    assert "gross_profit" not in {f for _, f in quarterly_of(doc)}


def test_net_income_is_the_parents_share_when_the_fpages_say_so():
    doc = quarter_table(DEC, [["Revenue", "10,000", "12,000", "14,000", "16,000"],
                              ["Net loss", "(1,000)", "(2,000)", "(3,000)", "(4,000)"],
                              ["Net loss attributable to Example Corp.", "(800)", "(1,600)", "(2,400)",
                               "(3,200)"]])
    year = fy_table("Year Ended December 31,", ["2025", "2024"],
                    [["Revenue", "52,000", "40,000"],
                     ["Net loss attributable to Example Corp.", "(8,000)", "(7,000)"]])
    got = quarterly_of(doc + year)
    assert got[(date(2025, 6, 30), "net_income")] == -1_600e3
    # A year that sums only the consolidated line takes that one.
    cons = fy_table("Year Ended December 31,", ["2025", "2024"],
                    [["Revenue", "52,000", "40,000"], ["Net loss", "(10,000)", "(9,000)"]])
    assert quarterly_of(doc + cons)[(date(2025, 6, 30), "net_income")] == -2_000e3


def test_a_header_with_year_columns_is_not_read_as_quarters():
    head = [["", "Three Months Ended", "", "", "Year Ended"],
            [""] + ["March 31, 2025", "June 30, 2025", "September 30, 2025", "December 31, 2025"]]
    doc = table("Quarterly Results of Operations", head,
                [["Revenue", "1", "2", "3", "4"]])
    assert quarterly_of(doc) == {}
    mixed = table("Quarterly Results of Operations",
                  [["", "Three Months Ended", "Year Ended"],
                   ["", "March 31, 2025", "June 30, 2025", "December 31, 2024"]],
                  [["Revenue", "1", "2", "9"]])
    assert quarterly_of(mixed) == {}

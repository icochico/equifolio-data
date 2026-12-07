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


# ── the share count and balance once the offering closes ───────────────────

ANT_CAPITALIZATION = Path(__file__).parent / "fixtures" / "ant_capitalization.html"
ANT_CLOSING_8K = Path(__file__).parent / "fixtures" / "ant_closing_8k.html"
#: The offering summary's legal totals, which count the Class N shares the
#: company's own subsidiary holds.
ANT_COVER = ("<p>Class A, Class N, Class T, Class E, and Class F common stock to be outstanding "
             "after this offering and the concurrent private placement 13,219,642,276 shares (or "
             "13,366,642,276 shares if the underwriters exercise their option)</p>")
#: The September balance sheet on the F-pages, and the summary's as-adjusted column.
ANT_BALANCE = (
    table("F-3 Anthropic, PBC Consolidated Balance Sheets (in millions)",
          [["", "December 31, 2025", "September 30, 2026"]],
          [["Cash and cash equivalents", "$20,000", "$95,562"],
           ["Short-term investments", "5,000", "36,283"],
           ["Total assets", "40,000", "154,320"],
           ["Total liabilities", "30,000", "146,683"],
           ["Total stockholders’ equity (deficit)", "(50,000)", "(149,873)"]])
    + _table("Consolidated Balance Sheet Data", [
        ["", "As of September 30, 2026", "", ""],
        ["(in millions)", "Actual", "Pro Forma(1)", "Pro Forma As Adjusted(2)"],
        ["Total assets", "$154,320", "$154,320", "$254,800"],
        ["Total liabilities", "$146,683", "$130,204", "$125,913"]]))


def ant_doc() -> str:
    return ANT_COVER + ANT_CAPITALIZATION.read_text() + ANT_BALANCE


def closing_rows(closing_8ks=(), doc: str | None = None) -> dict[tuple[str, str], float]:
    """(field, source) -> value of the rows dated the IPO."""
    if isinstance(closing_8ks, str):
        closing_8ks = [closing_8ks]
    rows = rows_for("ANT", 2130357, ANT_LISTING, doc or ant_doc(), {}, [], closing_8ks=closing_8ks)
    return {(r["field"], r["source"]): r["value"] for r in rows
            if r["period_end"] == ANT_LISTING["ipo_date"]}


def _cap(*labels: str) -> str:
    """A capitalization table of class lines (the reviewer's probe shape)."""
    return _table("Capitalization", [["", "Actual", "As Adjusted"]]
                  + [[label, "1", "2"] for label in labels])


def test_the_accounting_share_count_comes_from_the_capitalization_table():
    """The cover's 13.2B counts 846.8M Class N shares Anthropic's own
    subsidiary holds; the capitalization table counts them out. Class N gives
    both, issued and outstanding: outstanding is the count."""
    from src.transform.prospectus_financials import accounting_shares

    assert accounting_shares(ANT_CAPITALIZATION.read_text()) == (
        7_583_103_996 + 4_789_697_318 + 1 + 1)
    # A single class, "actual; as adjusted".
    one = _table("Capitalization", [
        ["", "Actual", "As Adjusted"],
        ["Common stock, $0.001 par value; 500,000,000 shares authorized; 20,000,000 shares "
         "issued and outstanding, actual; 25,000,000 shares issued and outstanding, as adjusted",
         "20", "25"]])
    assert accounting_shares(one) == 25_000_000
    # A class whose as-adjusted count cannot be read leaves no count at all.
    bad = _table("Capitalization", [
        ["", "Actual", "As Adjusted"],
        ["Class A common stock, par value $0.0001: 9,000 shares issued and outstanding, "
         "as adjusted", "", ""],
        ["Class B common stock, par value $0.0001: see note 4", "", ""]])
    assert accounting_shares(bad) is None
    assert accounting_shares("<p>No capitalization table.</p>") is None


def test_a_capitalization_count_below_the_shares_offered_is_in_thousands():
    """CSQR offers 50,000,000 shares, and its capitalization table ("in
    thousands, except share data") states 155,021 shares outstanding after it:
    the count is in thousands too. Read as filed it put the company at 155,021
    shares against 166.6 million on its first 10-Q cover. Its par column cannot
    tell (155,021 x $0.01 is $1,550 either way); the offering can."""
    from src.transform.prospectus_financials import share_count

    def doc(offered: str, after: str) -> str:
        return (f"<p>PROSPECTUS {offered} shares of common stock</p>"
                + _table("Capitalization (in thousands, except share data)", [
                    ["", "Actual", "Pro Forma As Adjusted"],
                    ["Common stock – $0.01 par value; no shares issued and outstanding (actual); "
                     f"{after} shares issued and outstanding (pro forma as adjusted)", "—", "1,550"]]))
    assert share_count(doc("50,000,000", "155,021")) == (155_021_000, "424B4 capitalization")
    # A resale of about as many shares as are outstanding: left as filed.
    assert share_count(doc("34,213,618", "30,852,457")) == (30_852_457, "424B4 capitalization")


def test_the_common_capitalization_phrasings_are_read():
    """The reviewer's probes of other filers' tables. The clause read is the
    last that says "as adjusted" and holds a count."""
    from src.transform.prospectus_financials import accounting_shares

    cases = {
        "authorized first": _cap(
            "Common stock, $0.0001 par value per share; 1,000,000,000 shares authorized, "
            "actual, pro forma and pro forma as adjusted; 20,000,000 shares issued and "
            "outstanding, actual; 30,000,000 shares issued and outstanding, pro forma; "
            "35,000,000 shares issued and outstanding, pro forma as adjusted"),
        "typical": _cap(
            "Common stock, $0.001 par value; 100,000,000 shares authorized, 20,000,000 shares "
            "issued and outstanding, actual; 500,000,000 shares authorized, 30,000,000 shares "
            "issued and outstanding, pro forma; 500,000,000 shares authorized, 35,000,000 shares "
            "issued and outstanding, pro forma as adjusted"),
        "respectively": _cap(
            "Common stock, $0.001 par value; 500,000,000 shares authorized; 20,000,000, 30,000,000 "
            "and 35,000,000 shares issued and outstanding, actual, pro forma and pro forma as "
            "adjusted, respectively"),
        "commas only": _cap(
            "Common stock, $0.001 par value, 100,000,000 shares authorized, 20,000,000 shares "
            "issued and outstanding, actual, 30,000,000 shares issued and outstanding, pro forma "
            "and 35,000,000 shares issued and outstanding, pro forma as adjusted"),
        "shared pro forma clause": _cap(
            "Common stock, $0.001 par value; 100,000,000 shares authorized, 20,000,000 shares "
            "issued and outstanding, actual; 900,000,000 shares authorized, 35,000,000 shares "
            "issued and outstanding, pro forma and pro forma as adjusted"),
    }
    for name, doc in cases.items():
        assert accounting_shares(doc) == 35_000_000, name
    dual = _cap("Class A common stock, $0.0001 par value; 1,000,000,000 shares authorized; "
                "60,000,000 shares issued and outstanding, pro forma as adjusted",
                "Class B common stock, $0.0001 par value; 100,000,000 shares authorized; "
                "40,000,000 shares issued and outstanding, pro forma as adjusted")
    assert accounting_shares(dual) == 100_000_000
    # A class that converts at the IPO counts no shares.
    gone = _cap("Class A common stock, $0.0001 par value; 1,000,000,000 shares authorized; "
                "60,000,000 shares issued and outstanding, pro forma as adjusted",
                "Class B common stock, $0.0001 par value; 10 shares authorized, 5 issued and "
                "outstanding, actual; no shares authorized, issued and outstanding, pro forma as "
                "adjusted")
    assert accounting_shares(gone) == 60_000_000
    # A label split over two rows says no as-adjusted count on the class line.
    split = _cap("Common stock, $0.001 par value; 100,000,000 shares authorized,",
                 "20,000,000 shares issued and outstanding, actual; 35,000,000 shares issued and "
                 "outstanding, as adjusted")
    assert accounting_shares(split) is None


def test_a_common_stock_class_not_recognised_leaves_no_count():
    """A class line the reader does not know would drop that class from the
    total, and a total short by 40% still passed the half-the-cover guard."""
    from src.transform.prospectus_financials import accounting_shares, share_count

    a = ("Class A common stock, $0.0001 par value; 1,000,000,000 shares authorized; 60,000,000 "
         "shares issued and outstanding, pro forma as adjusted")
    convertible = _cap(a, "Class B convertible common stock, $0.0001 par value; 100,000,000 "
                          "shares authorized; 40,000,000 shares issued and outstanding, pro "
                          "forma as adjusted")
    nonvoting = _cap(
        "Voting common stock, $0.0001 par value; 1,000,000,000 shares authorized; 60,000,000 "
        "shares issued and outstanding, pro forma as adjusted",
        "Non-voting common stock, $0.0001 par value; 100,000,000 shares authorized; 40,000,000 "
        "shares issued and outstanding, pro forma as adjusted")
    cover = "<p>Common stock to be outstanding after this offering 100,000,000 shares</p>"
    for doc in (convertible, nonvoting):
        assert accounting_shares(doc) is None
        assert share_count(cover + doc) == (100_000_000, "424B4")
    # A preferred line that converts into common stock is not a common class.
    preferred = _cap(a, "Convertible preferred stock, $0.0001 par value, convertible into common "
                        "stock; no shares issued and outstanding, pro forma as adjusted")
    assert accounting_shares(preferred) == 60_000_000


def test_a_capitalization_count_above_the_cover_is_not_used():
    """The accounting count can only be the legal count or less."""
    from src.transform.prospectus_financials import share_count

    doc = ANT_COVER + _cap("Common stock, $0.001 par value; 20,000,000,000 shares issued and "
                           "outstanding, pro forma as adjusted")
    assert share_count(doc) == (13_219_642_276, "424B4")


def test_the_cover_gives_the_option_room():
    """The cover's "(or N shares if the underwriters exercise their option)"
    less its count is what a full exercise adds."""
    from src.transform.prospectus_financials import option_room

    assert option_room(ANT_COVER) == 147_000_000
    dual = ("Class A common stock to be outstanding after this offering 40,000,000 shares (or "
            "46,000,000 shares if the underwriters exercise their option in full). Class B common "
            "stock to be outstanding after this offering 60,000,000 shares.")
    assert option_room(dual) == 6_000_000
    plain = "Common stock to be outstanding after this offering 25,500,000 shares."
    assert option_room(plain) is None


def test_the_underwriters_option_from_the_closing_8k():
    from src.transform.prospectus_financials import underwriters_option

    assert underwriters_option(ANT_CLOSING_8K.read_text()) == (147_000_000, True, "company")
    partial = ("<p>On May 2, 2026, the underwriters partially exercised their option to purchase "
               "additional shares and purchased an additional 1,250,000 shares of common stock "
               "from the Company.</p>")
    assert underwriters_option(partial) == (1_250_000, False, "company")
    before = ("<p>The Company closed its IPO of 10,000,000 shares, including 600,000 shares sold "
              "pursuant to the partial exercise of the underwriters' option to purchase additional "
              "shares.</p>")
    assert underwriters_option(before) == (600_000, False, "company")
    # An option granted, not yet exercised, is no shares.
    granted = ("<p>The Company has granted the underwriters a 30-day option to purchase up to an "
               "additional 1,500,000 shares of common stock.</p>")
    assert underwriters_option(granted) is None
    assert underwriters_option("<p>Item 5.02 Departure of Directors.</p>") is None


def test_the_reviewers_8k_phrasings():
    """Each probe: an option not exercised, a count that is the offering's,
    an option sold by the selling stockholders."""
    from src.transform.prospectus_financials import underwriters_option

    none = {
        "remains exercisable": "The Company closed its IPO of 10,000,000 shares. The underwriters' "
        "option to purchase up to 1,500,000 additional shares remains exercisable through December "
        "20, 2026.",
        "have 30 days": "The Company closed its IPO of 10,000,000 shares. The underwriters have 30 "
        "days to exercise their option to purchase up to 1,500,000 additional shares.",
        "did not exercise": "The Company closed its IPO of 10,000,000 shares. The underwriters did "
        "not exercise their option to purchase 1,500,000 additional shares.",
        "earnings": "On December 10, 2026, Anthropic issued a press release announcing results. A "
        "copy is furnished as Exhibit 99.1.",
        "underwriting agreement": "On May 1, 2026, the Company entered into an underwriting "
        "agreement. Under it the underwriters hold an option, exercisable within 30 days, to "
        "purchase 1,500,000 additional shares.",
    }
    for name, text in none.items():
        assert underwriters_option(f"<p>{text}</p>") is None, name
    some = {
        # The offering's 11,500,000 is not the option's count; none is stated.
        "full, no number": ("The Company closed its IPO of 11,500,000 shares, including the full "
                            "exercise of the underwriters' option.", (None, True, "company")),
        "selling stockholders": ("On May 5, 2026, the Company closed its IPO of 11,500,000 "
                                 "shares, which included the exercise in full of the "
                                 "underwriters' option to purchase 1,500,000 additional shares "
                                 "from the selling stockholders.", (1_500_000, True, "selling")),
        "issued pursuant": ("On May 5, 2026, the Company closed its IPO of 11,500,000 shares of "
                            "common stock, which included 1,500,000 shares issued pursuant to the "
                            "exercise in full of the underwriters' option to purchase additional "
                            "shares.", (1_500_000, True, "company")),
        "in part": ("On June 1, 2026, the underwriters exercised their option in part and "
                    "purchased 700,000 additional shares from the Company.",
                    (700_000, False, "company")),
        "net proceeds after": ("The Company closed its IPO of 11,500,000 shares, including "
                               "1,500,000 shares pursuant to the underwriters' exercise in full of "
                               "their option, for net proceeds of $150,000,000 after deducting "
                               "underwriting discounts.", (1_500_000, True, "company")),
        "mixed, stated": ("The underwriters exercised in full their option to purchase 160,000,000 "
                          "additional shares, consisting of 147,000,000 shares from the Company "
                          "and 13,000,000 shares from the selling stockholders.",
                          (147_000_000, True, "company")),
        "mixed, not stated": ("The underwriters exercised in full their option to purchase "
                              "1,500,000 additional shares from the Company and the selling "
                              "stockholders.", (1_500_000, True, "mixed")),
    }
    for name, (text, want) in some.items():
        assert underwriters_option(f"<p>{text}</p>") == want, name


def test_without_the_closing_8k_the_count_is_the_accounting_count():
    got = closing_rows()
    assert got[("shares_outstanding", "424B4 capitalization")] == 12_372_801_316
    assert not [k for k in got if k[0] == "shares_outstanding" and k[1] != "424B4 capitalization"]
    # The as-adjusted balance is the prospectus's base case.
    assert got[("cash_and_equivalents", "424B4 as adjusted")] == 196_068e6
    assert got[("stockholders_equity", "424B4 as adjusted")] == 128_887e6
    assert got[("total_assets", "424B4 as adjusted")] == 254_800e6


FULL_BALANCE = {"cash_and_equivalents": 208_317e6, "short_term_investments": 36_283e6,
                "stockholders_equity": 141_100e6, "total_assets": 267_049e6,
                "total_liabilities": 125_913e6, "debt_noncurrent": 109_742e6}


def option_of(got):
    """(shares row, the as-adjusted rows' source) of `closing_rows`."""
    shares = [(k[1], v) for k, v in got.items() if k[0] == "shares_outstanding"]
    sources = {k[1] for k in got if k[0] != "shares_outstanding"}
    assert len(shares) == 1 and len(sources) == 1
    return shares[0], sources.pop()


def test_the_closing_8k_adds_the_option_and_its_proceeds():
    """Anthropic's underwriters bought all 147M option shares: the count, and
    the balance the prospectus gave for a full exercise."""
    got = closing_rows(ANT_CLOSING_8K.read_text())
    shares = {k[1]: v for k, v in got.items() if k[0] == "shares_outstanding"}
    assert shares == {"424B4 capitalization + 8-K option": 12_519_801_316}
    adjusted = {k[0]: v for k, v in got.items() if k[1] == "424B4 as adjusted + 8-K option"}
    assert adjusted == FULL_BALANCE
    assert not [k for k in got if k[1] == "424B4 as adjusted"]


def test_a_partial_exercise_adds_only_its_shares():
    partial = ("<p>On November 24, 2026, the underwriters partially exercised their option to "
               "purchase additional shares and purchased an additional 50,000,000 shares of "
               "Class A Common Stock from the Company.</p>")
    got = closing_rows(partial)
    count = got[("shares_outstanding", "424B4 capitalization + 8-K option")]
    assert count == 12_372_801_316 + 50_000_000
    # The prospectus gives no balance for a part exercise: the base case stays.
    assert got[("cash_and_equivalents", "424B4 as adjusted")] == 196_068e6
    assert not [k for k in got if k[1] == "424B4 as adjusted + 8-K option"]


BASE = ("424B4 capitalization", 12_372_801_316)


def test_an_option_the_8k_and_the_cover_disagree_on_is_dropped():
    def ek(text):
        return f"<p>{text}</p>"

    # A full exercise of a count the cover does not allow for is a misread.
    wrong = ek("On November 24, 2026, the underwriters exercised in full their option to purchase "
               "100,000,000 additional shares from the Company.")
    assert option_of(closing_rows(wrong)) == (BASE, "424B4 as adjusted")
    # A part exercise above the room is too.
    over = ek("On November 24, 2026, the underwriters partially exercised their option and "
              "purchased 200,000,000 additional shares from the Company.")
    assert option_of(closing_rows(over)) == (BASE, "424B4 as adjusted")
    # A full exercise with no number takes the cover's room.
    bare = ek("The Company closed its IPO, including the full exercise of the underwriters' "
              "option.")
    assert option_of(closing_rows(bare)) == (
        ("424B4 capitalization + 8-K option", 12_519_801_316), "424B4 as adjusted + 8-K option")


def test_shares_the_selling_stockholders_sold_add_nothing():
    """Existing shares changing hands: no new shares, no proceeds."""
    selling = ("<p>On November 24, 2026, the Company closed its IPO, which included the "
               "exercise in full of the underwriters' option to purchase 147,000,000 additional "
               "shares from the selling stockholders.</p>")
    assert option_of(closing_rows(selling)) == (BASE, "424B4 as adjusted")
    # Both sellers and the company's part not stated: dropped.
    mixed = ("<p>The underwriters exercised in full their option to purchase 147,000,000 "
             "additional shares from the Company and the selling stockholders.</p>")
    assert option_of(closing_rows(mixed)) == (BASE, "424B4 as adjusted")
    # The company's part stated: only that part, and a full exercise takes the balance.
    stated = ("<p>The underwriters exercised in full their option to purchase 160,000,000 "
              "additional shares, consisting of 147,000,000 shares from the Company and "
              "13,000,000 shares from the selling stockholders.</p>")
    (source, count), adjusted = option_of(closing_rows(stated))
    assert count == 12_519_801_316 and adjusted == "424B4 as adjusted + 8-K option"
    # A part exercise of a mixed option: the company's part, no balance swap.
    part = ("<p>The underwriters partially exercised their option, purchasing 50,000,000 shares "
            "from the Company and 5,000,000 shares from the selling stockholders.</p>")
    (source, count), adjusted = option_of(closing_rows(part))
    assert count == 12_372_801_316 + 50_000_000 and adjusted == "424B4 as adjusted"


def test_exercises_across_8ks_add_up_to_the_room():
    first = ("<p>On November 24, 2026, the underwriters partially exercised their option and "
             "purchased 100,000,000 additional shares from the Company.</p>")
    second = ("<p>On December 18, 2026, the underwriters exercised their option in part and "
              "purchased 47,000,000 additional shares from the Company.</p>")
    got = closing_rows([first, second])
    # Together a full exercise: the full-exercise balance.
    assert option_of(got) == (("424B4 capitalization + 8-K option", 12_519_801_316),
                              "424B4 as adjusted + 8-K option")
    # A later 8-K that repeats a full exercise is not counted twice.
    ant = ANT_CLOSING_8K.read_text()
    assert option_of(closing_rows([ant, ant]))[0] == (
        "424B4 capitalization + 8-K option", 12_519_801_316)


def test_a_capitalization_count_far_below_the_cover_is_not_used():
    """Half the legal total or less is a misread table, not a subsidiary's
    holding: the cover stands."""
    doc = ANT_COVER + _table("Capitalization", [
        ["", "Actual", "As Adjusted"],
        ["Class A common stock, par value $0.00001: 1,000,000 shares issued and outstanding, "
         "actual; 2,000,000 shares issued and outstanding, as adjusted", "", ""]])
    got = closing_rows((), doc)
    assert got == {("shares_outstanding", "424B4"): 13_219_642_276}
    got = closing_rows(ANT_CLOSING_8K.read_text(), doc)
    assert got == {("shares_outstanding", "424B4 + 8-K option"): 13_219_642_276 + 147_000_000}


ACC_PRE, ACC_CLOSE = "0001628280-26-075001", "0001628280-26-075973"


def _index(acc):
    return (f"https://www.sec.gov/Archives/edgar/data/2130357/{acc.replace('-', '')}/"
            f"{acc}-index.htm")


def _edgar(monkeypatch, docs, fetched, missing=()):
    """EDGAR stubbed: each index names `{acc}.htm`, unless the accession is in
    `missing`; a document in `docs` that is an exception is raised."""
    from src.ingest import sec

    def main_document(index_url):
        acc = index_url.rsplit("/", 1)[-1].removesuffix("-index.htm")
        fetched.append(index_url)
        if acc in missing:
            return None
        return f"https://www.sec.gov/Archives/edgar/data/2130357/{acc.replace('-', '')}/{acc}.htm"

    def get_text(url):
        fetched.append(url)
        got = docs[url.rsplit("/", 1)[-1].removesuffix(".htm")]
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(sec, "main_document", main_document)
    monkeypatch.setattr(sec, "get_text", get_text)


def test_the_8k_events_are_read_in_one_query():
    from src.transform import prospectus_financials as pf

    queries = []

    class CH:
        def query(self, sql, parameters=None):
            queries.append((sql, parameters))

            class R:
                result_rows = [(2130357, ACC_CLOSE, date(2026, 11, 25), _index(ACC_CLOSE)),
                               (2130357, ACC_PRE, date(2026, 11, 21), _index(ACC_PRE)),
                               (99, "0000000099-26-000001", date(2026, 3, 2), "u")]
            return R()

    got = pf.closing_8k_events(CH(), [(2130357, date(2026, 11, 20)), (99, date(2026, 3, 1))])
    assert len(queries) == 1
    assert queries[0][1] == {"c": [2130357, 99], "a": date(2026, 3, 1)}
    assert got == {2130357: [(ACC_PRE, date(2026, 11, 21), _index(ACC_PRE)),
                             (ACC_CLOSE, date(2026, 11, 25), _index(ACC_CLOSE))],
                   99: [("0000000099-26-000001", date(2026, 3, 2), "u")]}
    assert pf.closing_8k_events(CH(), []) == {}


def test_the_closing_8k_is_found_once_then_read_from_bronze(tmp_path, monkeypatch):
    """The 8-Ks the company filed in the five weeks after its IPO that report
    an exercise. A daily build reads bronze, not EDGAR."""
    from src.transform import prospectus_financials as pf

    events = [(ACC_PRE, date(2026, 11, 21), _index(ACC_PRE)),
              (ACC_CLOSE, date(2026, 11, 25), _index(ACC_CLOSE)),
              ("0001628280-26-079999", date(2026, 12, 26), _index("0001628280-26-079999"))]
    docs = {ACC_PRE: "<p>Item 5.03 Amendments to Articles of Incorporation.</p>",
            ACC_CLOSE: ANT_CLOSING_8K.read_text()}
    fetched: list[str] = []
    _edgar(monkeypatch, docs, fetched)
    got = pf._closing_8ks(str(tmp_path), 2130357, date(2026, 11, 20), events)
    assert got == [ANT_CLOSING_8K.read_text()]
    # The 8-K after the 35 days is not read.
    assert len(fetched) == 4
    bronze = tmp_path / "bronze" / "sec" / "prospectus"
    assert (bronze / f"2130357_{ACC_CLOSE}.htm.gz").exists()
    fetched.clear()
    assert pf._closing_8ks(str(tmp_path), 2130357, date(2026, 11, 20), events) == got
    assert fetched == []
    # Nothing filed yet: no 8-K.
    assert pf._closing_8ks(str(tmp_path), 2130357, date(2026, 11, 20), []) == []


def test_one_8k_that_fails_does_not_hide_the_next(tmp_path, monkeypatch):
    from src.transform import prospectus_financials as pf

    events = [(ACC_PRE, date(2026, 11, 21), _index(ACC_PRE)),
              (ACC_CLOSE, date(2026, 11, 25), _index(ACC_CLOSE))]
    fetched: list[str] = []
    _edgar(monkeypatch, {ACC_PRE: RuntimeError("404"), ACC_CLOSE: ANT_CLOSING_8K.read_text()},
           fetched)
    assert pf._closing_8ks(str(tmp_path), 2130357, date(2026, 11, 20), events) == [
        ANT_CLOSING_8K.read_text()]
    # The failed one is not cached, so it is asked again next run.
    assert not (tmp_path / "bronze" / "sec" / "prospectus" / f"2130357_{ACC_PRE}.htm.gz").exists()


def test_an_index_naming_no_8k_is_kept_empty(tmp_path, monkeypatch):
    from src.transform import prospectus_financials as pf

    events = [(ACC_PRE, date(2026, 11, 21), _index(ACC_PRE))]
    fetched: list[str] = []
    _edgar(monkeypatch, {}, fetched, missing={ACC_PRE})
    assert pf._closing_8ks(str(tmp_path), 2130357, date(2026, 11, 20), events) == []
    assert fetched == [_index(ACC_PRE)]
    path = tmp_path / "bronze" / "sec" / "prospectus" / f"2130357_{ACC_PRE}.htm.gz"
    assert path.exists()
    fetched.clear()
    assert pf._closing_8ks(str(tmp_path), 2130357, date(2026, 11, 20), events) == []
    assert fetched == []


def test_the_main_document_is_the_8k_not_an_exhibit(monkeypatch):
    from src.ingest import sec

    index = ('<table><tr><th>Seq</th></tr>'
             '<tr><td>1</td><td>8-K</td><td><a href="/ix?doc=/Archives/edgar/data/2130357/'
             '000162828026075973/ant-20261125.htm">ant-20261125.htm</a></td><td>8-K</td></tr>'
             '<tr><td>2</td><td>EX-99.1</td><td><a href="/Archives/edgar/data/2130357/'
             '000162828026075973/ex991.htm">ex991.htm</a></td><td>EX-99.1</td></tr></table>')
    monkeypatch.setattr(sec, "get_text", lambda url: index)
    assert sec.main_document(_index(ACC_CLOSE)) == (
        "https://www.sec.gov/Archives/edgar/data/2130357/000162828026075973/ant-20261125.htm")
    monkeypatch.setattr(sec, "get_text", lambda url: "<table><tr><td>EX-99.1</td></tr></table>")
    assert sec.main_document(_index(ACC_CLOSE)) is None

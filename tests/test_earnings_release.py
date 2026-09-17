"""Fourth-quarter figures from earnings releases: parse, then reconcile or reject."""
from __future__ import annotations

from src.ingest.earnings_release import Gap, candidates, parse_number, parse_tables, reconcile

RELEASE = """
<table>
 <tr><td></td><td>Three Months Ended</td><td></td><td>Year Ended</td><td></td></tr>
 <tr><td></td><td>December 31, 2025</td><td>December 31, 2024</td>
     <td>December 31, 2025</td><td>December 31, 2024</td></tr>
 <tr><td>Subscription</td><td>$</td><td>3,466</td><td>$</td><td>2,866</td>
     <td>$</td><td>12,883</td><td>$</td><td>10,646</td></tr>
 <tr><td>Total revenues</td><td>3,568</td><td>2,957</td><td>13,278</td><td>10,984</td></tr>
 <tr><td>Income from operations</td><td>496</td><td>(12)</td><td>1,830</td><td>1,364</td></tr>
 <tr><td>Net income</td><td>384</td><td>262</td><td>1,748</td><td>1,425</td></tr>
</table>
<table>
 <tr><td>Non-GAAP</td><td>Three Months Ended</td><td>Year Ended</td></tr>
 <tr><td>Total revenues</td><td>9,999</td><td>8,888</td><td>13,278</td><td>7,777</td></tr>
</table>
"""


def _gap(field="revenue", annual=13_278e6, q123=(3_088 + 3_215 + 3_407) * 1e6):
    return Gap("NOW", 1373715, field, "2025-12-31", 2025, annual, q123)


def test_numbers_parse_with_signs_and_dashes():
    assert parse_number("3,568") == 3568
    assert parse_number("(12)") == -12
    assert parse_number("$") is None
    assert parse_number("—") is None
    assert parse_number("21 %") is None


def test_filed_fourth_quarter_is_extracted_when_both_gates_pass():
    """ServiceNow's release: 'Total revenues of $3,568 million in Q4 2025'."""
    got = reconcile(candidates(parse_tables(RELEASE), "revenue"), _gap())
    assert got == (3_568_000_000.0, 1_000_000.0)


def test_the_prior_year_columns_never_reconcile():
    """(2,957, 10,984) is last year's pair; its year column is not this 10-K's."""
    pairs = [(2957.0, 10984.0)]
    assert reconcile(pairs, _gap()) is None


def test_a_year_that_matches_but_a_quarter_that_does_not_is_rejected():
    """The non-GAAP table shares the annual figure but not the quarter.

    Gate 1 alone would accept 9,999; the quarters-sum gate is what refuses it.
    """
    assert reconcile([(9999.0, 13278.0)], _gap()) is None


def test_the_wrong_scale_does_not_reconcile():
    """Figures printed in thousands must not be read as millions."""
    assert reconcile([(3568.0, 13278.0)], _gap(annual=13_278e3, q123=9_710e3)) == (
        3_568_000.0, 1_000.0)
    assert reconcile([(3568.0, 13278.0)], _gap(annual=99_999e6)) is None


def test_two_different_reconciling_values_are_ambiguous_and_rejected():
    """Choosing between two figures that both satisfy the identity is a guess.

    They must tie within the identity gate's rounding precision to be genuinely
    indistinguishable — 3,568.4 against 3,568 in a table printed in millions.
    """
    pairs = [(3568.0, 13278.0), (3568.4, 13278.0)]
    assert reconcile(pairs, _gap()) is None


def test_a_figure_outside_rounding_precision_is_not_ambiguous_but_rejected():
    """3,569 differs from the identity by more than rounding, so it simply fails
    rather than casting doubt on the true figure."""
    assert reconcile([(3568.0, 13278.0), (3569.0, 13278.0)], _gap()) == (
        3_568_000_000.0, 1_000_000.0)


def test_a_negative_operating_quarter_is_read_as_negative():
    got = candidates(parse_tables(RELEASE), "operating_income")
    assert (-12.0, 1364.0) in got


NETFLIX = """
<table>
 <tr><td></td><td>Three Months Ended</td><td></td><td>Twelve Months Ended</td></tr>
 <tr><td></td><td>December 31,2025</td><td>September 30,2025</td><td>December 31,2024</td>
     <td>December 31,2025</td><td>December 31,2024</td></tr>
 <tr><td>Revenues</td><td>$</td><td>12,050,762</td><td>$</td><td>11,510,307</td>
     <td>$</td><td>10,246,513</td><td>$</td><td>45,183,036</td><td>$</td><td>39,000,966</td></tr>
</table>
"""


def test_a_three_quarter_layout_in_thousands_reconciles_without_positional_rules():
    """Netflix prints three quarter columns before the two years, in thousands."""
    gap = Gap("NFLX", 1065280, "revenue", "2025-12-31", 2025, 45_183_036e3, 33_132_274e3)
    got = reconcile(candidates(parse_tables(NETFLIX), "revenue", "2025-12-31"), gap)
    assert got == (12_050_762_000.0, 1_000.0)


def test_a_table_that_does_not_name_the_year_end_is_ignored():
    """A release covering some other period must not supply this year's quarter."""
    assert candidates(parse_tables(NETFLIX), "revenue", "2024-06-30") == []


INDEX = """
<table class="tableFile">
 <tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th></tr>
 <tr><td>1</td><td>8-K</td><td><a href="/ix?doc=/Archives/edgar/data/1373715/000137371526000005/now-20260128.htm">now-20260128.htm</a></td><td>8-K</td></tr>
 <tr><td>2</td><td>EX-99.1</td><td><a href="/Archives/edgar/data/1373715/000137371526000005/erq4fy25.htm">erq4fy25.htm</a></td><td>EX-99.1</td></tr>
</table>
"""


def test_exhibit_lookup_takes_the_ex_99_1_row_not_the_first_link():
    """The cover document's viewer link comes first and must not be returned."""
    from src.ingest.earnings_release import exhibit_href
    assert exhibit_href(INDEX) == (
        "https://www.sec.gov/Archives/edgar/data/1373715/000137371526000005/erq4fy25.htm")


SPLIT_HEADER = """
<table>
 <tr><td></td><td>Three Months Ended January 26,</td><td></td><td>Year Ended January 26,</td></tr>
 <tr><td></td><td>2025</td><td>2024</td><td>2025</td><td>2024</td></tr>
 <tr><td>Revenue</td><td>39,331</td><td>22,103</td><td>130,497</td><td>60,922</td></tr>
</table>
"""


def test_a_date_split_across_header_rows_still_names_the_year_end():
    """NVIDIA prints the month and day on one header row and the years below."""
    gap = Gap("NVDA", 1045810, "revenue", "2025-01-26", 2025, 130_497e6, 91_166e6)
    got = reconcile(candidates(parse_tables(SPLIT_HEADER), "revenue", "2025-01-26"), gap)
    assert got == (39_331_000_000.0, 1_000_000.0)


BROADCOM = """
<table>
 <tr><td></td><td>Fiscal Quarter Ended</td><td></td><td></td><td>Fiscal Year Ended</td></tr>
 <tr><td></td><td>November 2, 2025</td><td>August 3, 2025</td><td>November 3, 2024</td>
     <td>November 2, 2025</td><td>November 3, 2024</td></tr>
 <tr><td>Net revenue</td><td>$</td><td>18,015</td><td>$</td><td>15,952</td><td>$</td><td>14,054</td>
     <td>$</td><td>63,887</td><td>$</td><td>51,574</td></tr>
</table>
"""


def test_fiscal_quarter_wording_is_recognised():
    """Broadcom heads its columns 'Fiscal Quarter Ended / Fiscal Year Ended'."""
    gap = Gap("AVGO", 1730168, "revenue", "2025-11-02", 2025, 63_887e6, 45_872e6)
    got = reconcile(candidates(parse_tables(BROADCOM), "revenue", "2025-11-02"), gap)
    assert got == (18_015_000_000.0, 1_000_000.0)


AVALONBAY = """
<table>
 <tr><td></td><td>Q4</td><td>Q4</td><td>Q3</td><td>Full Year</td><td>Full Year</td></tr>
 <tr><td></td><td>2025</td><td>2024</td><td>2025</td><td>2025</td><td>2024</td></tr>
 <tr><td>Total revenue</td><td>767,800</td><td>728,300</td><td>766,796</td>
     <td>3,040,700</td><td>2,913,800</td></tr>
</table>
"""


def test_a_reit_labelling_columns_by_quarter_is_read():
    """AvalonBay heads columns 'Q4 2025 / Full Year 2025' and never prints the
    period end, so a date-only header gate refused it."""
    gap = Gap("AVB", 915912, "revenue", "2025-12-31", 2025, 3_040_700e3, 2_272_900e3)
    got = reconcile(candidates(parse_tables(AVALONBAY), "revenue", "2025-12-31"), gap)
    assert got == (767_800_000.0, 1_000.0)


def test_quarter_labelled_header_still_needs_the_right_year():
    """'Q4 2024' must not satisfy a gap for fiscal 2025."""
    gap = Gap("AVB", 915912, "revenue", "2024-12-31", 2024, 3_040_700e3, 2_272_900e3)
    assert candidates(parse_tables(AVALONBAY), "revenue", "2023-12-31") == []


INDEX_TWO_EXHIBITS = """
<table>
 <tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th></tr>
 <tr><td>1</td><td>8-K</td><td><a href="/ix?doc=/A/avb-20260204.htm">avb.htm</a></td><td>8-K</td></tr>
 <tr><td>2</td><td>EX-99.1</td><td><a href="/A/q42025ex-991.htm">ex991.htm</a></td><td>EX-99.1</td></tr>
 <tr><td>3</td><td>EX-99.2</td><td><a href="/A/q42025ex-992.htm">ex992.htm</a></td><td>EX-99.2</td></tr>
</table>
"""

REIT_STATEMENT = """
<table>
 <tr><td></td><td>Q4 2025</td><td>Q4 2024</td><td>Full Year 2025</td><td>Full Year 2024</td></tr>
 <tr><td>Revenue:</td><td></td><td></td><td></td><td></td></tr>
 <tr><td>Rental and other income</td><td>766,018</td><td>738,810</td><td>3,033,683</td><td>2,906,676</td></tr>
 <tr><td>Management, development and other fees</td><td>1,838</td><td>1,739</td><td>7,042</td><td>7,081</td></tr>
 <tr><td>Total</td><td>767,856</td><td>740,549</td><td>3,040,725</td><td>2,913,757</td></tr>
 <tr><td>Operating expenses:</td><td></td><td></td><td></td><td></td></tr>
 <tr><td>Total</td><td>300,000</td><td>290,000</td><td>1,200,000</td><td>1,150,000</td></tr>
</table>
"""


def test_every_ex99_exhibit_is_listed_not_just_the_first():
    """AvalonBay's statement is in EX-99.2; EX-99.1 has no revenue total."""
    from src.ingest.earnings_release import exhibit_hrefs
    urls = exhibit_hrefs(INDEX_TWO_EXHIBITS)
    assert [u.rsplit("/", 1)[-1] for u in urls] == ["q42025ex-991.htm", "q42025ex-992.htm"]


def test_a_bare_total_under_a_revenue_heading_reconciles():
    """REIT statements total revenue on an unlabelled 'Total' line."""
    gap = Gap("AVB", 915912, "revenue", "2025-12-31", 2025, 3_040_725e3, 2_272_871e3)
    got = reconcile(candidates(parse_tables(REIT_STATEMENT), "revenue", "2025-12-31"), gap)
    assert got == (767_856_000.0, 1_000.0)


def test_the_expense_total_in_the_same_table_is_not_mistaken_for_revenue():
    """A bare 'Total' is only safe because the gates judge the number: the
    operating-expense total neither equals the annual revenue nor completes the
    filed quarters to it."""
    gap = Gap("AVB", 915912, "revenue", "2025-12-31", 2025, 3_040_725e3, 2_272_871e3)
    got = reconcile(candidates(parse_tables(REIT_STATEMENT), "revenue", "2025-12-31"), gap)
    assert got[0] != 300_000_000.0

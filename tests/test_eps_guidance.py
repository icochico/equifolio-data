"""EPS guidance read from a company's own earnings release."""
import pytest

from src.ingest.eps_guidance import midpoint, parse_guidance, parse_reported


def one(text):
    rows = parse_guidance(text)
    assert len(rows) == 1, rows
    return rows[0]


def test_a_quarter_range_is_kept_as_a_range():
    r = one("For the fourth quarter, the Company expects non-GAAP diluted earnings per share "
            "of $1.20 to $1.30.")
    assert (r["scope"], r["basis"]) == ("quarter", "non-gaap")
    assert (r["eps_low"], r["eps_high"]) == (1.20, 1.30)
    assert midpoint(r) == pytest.approx(1.25)


@pytest.mark.parametrize("text, low, high", [
    ("The Company expects full-year GAAP EPS in the range of $5.00 - $5.20.", 5.00, 5.20),
    ("For fiscal 2027 we expect GAAP earnings per share of $2.10–$2.20.", 2.10, 2.20),
    ("We anticipate GAAP EPS for the full year of $4.15 and $4.35.", 4.15, 4.35),
])
def test_range_punctuation(text, low, high):
    r = one(text)
    assert (r["eps_low"], r["eps_high"]) == (low, high)


def test_a_single_figure_is_a_range_of_one():
    r = one("Fourth quarter non-GAAP EPS is expected to be approximately $0.75.")
    assert (r["eps_low"], r["eps_high"]) == (0.75, 0.75)
    assert midpoint(r) == 0.75


def test_gaap_and_non_gaap_are_recorded_separately():
    rows = parse_guidance(
        "For the fourth quarter, the Company expects GAAP earnings per share of $0.40 to $0.44. "
        "The Company expects fourth quarter non-GAAP earnings per share of $1.20 to $1.30."
    )
    assert {(r["basis"], r["eps_low"]) for r in rows} == {("gaap", 0.40), ("non-gaap", 1.20)}


def test_a_loss_is_read_as_negative():
    r = one("The Company expects a fourth quarter GAAP net loss per share of $(0.35) to $(0.25).")
    assert r["eps_low"] == -0.35 and r["eps_high"] == -0.25


def test_revenue_guidance_is_not_eps_guidance():
    """The same paragraph carries revenue in billions and EPS in dollars."""
    assert parse_guidance(
        "The Company expects fourth quarter subscription revenues of $3.16 billion to $3.17 billion."
    ) == []


def test_a_sentence_without_a_period_is_skipped():
    assert parse_guidance("The Company expects non-GAAP earnings per share of $1.20 to $1.30.") == []


def test_a_sentence_naming_both_a_quarter_and_a_year_is_ambiguous():
    assert parse_guidance(
        "For the fourth quarter and the full year, the Company expects GAAP EPS of $1.00 to $1.10."
    ) == []


def test_a_release_that_does_not_say_gaap_or_non_gaap_is_skipped():
    """A guess at the basis is a wrong label on a right number."""
    assert parse_guidance(
        "For the fourth quarter, the Company expects earnings per share of $1.20 to $1.30."
    ) == []


def test_a_backward_looking_sentence_is_not_guidance():
    assert parse_guidance(
        "For the fourth quarter, the Company reported non-GAAP earnings per share of $1.20."
    ) == []


def test_a_figure_far_outside_a_plausible_eps_is_a_misread():
    assert parse_guidance(
        "The Company expects full-year non-GAAP EPS impact of $1,250 million."
    ) == []


def test_the_sentence_is_kept_so_a_figure_can_be_checked():
    r = one("For the fourth quarter of fiscal 2027, the Company expects non-GAAP diluted "
            "earnings per share of $1.20 to $1.30.")
    assert "fourth quarter" in r["evidence"] and "$1.20" in r["evidence"]


# Both of these are sentences from AbbVie's 8-K of 2026-07-31, which the
# synthetic cases above did not resemble.

def test_an_update_records_the_new_range_not_the_withdrawn_one():
    r = one("As a result, AbbVie is updating its adjusted diluted EPS guidance range for the "
            "full year 2026 from $13.91 - $14.11 to $13.87 - $14.07, reflecting a change.")
    assert (r["eps_low"], r["eps_high"]) == (13.87, 14.07)


def test_a_component_of_the_guidance_is_not_the_guidance():
    """'includes an unfavorable impact of $0.58 per share related to acquired
    IPR&D' is an item inside the outlook, not the outlook."""
    assert parse_guidance(
        "The company's 2026 adjusted diluted EPS guidance includes an unfavorable impact of "
        "$0.58 per share related to acquired IPR&D and milestones expense incurred year to date."
    ) == []


def test_a_change_amount_at_the_end_is_not_the_guidance():
    """AbbVie's sentence ends '...to $13.87 - $14.07, reflecting a change of
    $0.04'. The last amount on the line is the size of the change."""
    r = one("As a result, AbbVie is updating its adjusted diluted EPS guidance range for the "
            "full year 2026 from $13.91 - $14.11 to $13.87 - $14.07, reflecting a change of $0.04.")
    assert (r["eps_low"], r["eps_high"]) == (13.87, 14.07)


# ── Reported figures ─────────────────────────────────────────────────────────

def test_a_reported_non_gaap_figure_is_read():
    rows = parse_reported("Non-GAAP diluted earnings per share was $0.90 for the quarter.")
    assert rows == [{"basis": "non-gaap", "eps": 0.90,
                     "evidence": "Non-GAAP diluted earnings per share was $0.90 for the quarter."}]


def test_both_bases_are_read_from_one_release():
    rows = parse_reported(
        "GAAP diluted earnings per share was $0.29. Non-GAAP diluted earnings per share was $0.90."
    )
    assert {(r["basis"], r["eps"]) for r in rows} == {("gaap", 0.29), ("non-gaap", 0.90)}


def test_guidance_is_not_mistaken_for_a_reported_figure():
    assert parse_reported(
        "For the fourth quarter, the Company expects non-GAAP earnings per share of $1.20 to $1.30."
    ) == []


def test_a_sentence_naming_two_quarters_is_left_alone():
    """'$0.90, compared with $0.77 a year ago' carries two quarters, and which
    one the figure belongs to is not worth guessing."""
    assert parse_reported(
        "Non-GAAP diluted EPS was $0.90, compared with $0.77 in the same quarter last year."
    ) == []


def test_a_component_is_not_the_reported_figure():
    assert parse_reported(
        "GAAP results were reduced by an impact of $0.12 per share related to restructuring."
    ) == []


def test_a_reconciliation_heading_does_not_relabel_the_gaap_row():
    """ServiceNow's release: a "Non-GAAP Reconciliation" heading sits above
    both rows, and reading the basis from the run-up made them identical."""
    rows = parse_reported(
        "Non-GAAP Reconciliation (in millions, except per share data) (unaudited) "
        "Three Months Ended June 30, 2026 "
        "Net income per share - diluted (2) $ 0.29 $ 0.37 $ 0.74 $ 0.82 "
        "Non-GAAP net income per share - diluted (2)(3) $ 0.90 $ 0.81 $ 1.87 $ 1.62"
    )
    assert {(r["basis"], r["eps"]) for r in rows} == {("gaap", 0.29), ("non-gaap", 0.90)}


def test_only_the_first_column_is_read():
    """The columns run: this quarter, the year-ago quarter, then six months."""
    rows = parse_reported("Non-GAAP net income per share - diluted $ 0.90 $ 0.81 $ 1.87 $ 1.62")
    assert rows == [{"basis": "non-gaap", "eps": 0.90, "evidence": rows[0]["evidence"]}]


def test_a_diluted_row_supersedes_the_basic_one_beside_it():
    rows = parse_reported(
        "Non-GAAP net income per share - basic (2) (3) $ 0.92 $ 0.83 "
        "Non-GAAP net income per share - diluted (2)(3) $ 0.90 $ 0.81"
    )
    assert [(r["basis"], r["eps"]) for r in rows] == [("non-gaap", 0.90)]


def test_a_reconciliation_table_is_not_read_as_guidance():
    """SmartStop, 2026-09-29: a GAAP-to-FFO table heading flattened into its cells."""
    assert parse_guidance(
        "Reconciliation of the Range of Estimated GAAP Fully Diluted Net Income Per Share and OP "
        "Unit to Estimated Fully Diluted FFO, As Adjusted Per Share and OP Unit The following "
        "table presents a reconciliation of the range of estimated GAAP net income (loss) per "
        "share to estimated fully diluted FFO, as adjusted per share, as provided in SmartStop's "
        "Outlook for Full Year 2026: Ranges for 2026 Annual Assumptions Low End High End Net "
        "income per share $0.49 $0.55 FFO, as adjusted per share $2.53 $2.59") == []


TERADATA_Q2_2026 = (
    "Free cash flow was $105 million compared to $39 million (3) Outlook For the third quarter "
    "of 2026: • Total revenue in the range of -6% to -4% year-over-year • GAAP diluted EPS is "
    "expected to be in the range of $0.27 to $0.31 per share • Non-GAAP diluted EPS is expected "
    "to be in the range of $0.55 to $0.59 per share (2) For the full year 2026, Teradata "
    "increases the following ranges: • GAAP diluted EPS is now expected to be in the range of "
    "$4.43 to $4.51 • Non-GAAP diluted EPS in the range of $2.65 to $2.73 per share (2) • Cash "
    "flow from operations of $665 million to $685 million Earnings Conference Call The "
    "conference call will begin at 1:30 p.m. PT on August 4, 2026."
)


def test_bullets_take_their_period_from_the_heading_above_them():
    """Teradata states the period once, in a lead-in, and lists the ranges as
    bullets that name none. Read sentence by sentence, the quarter's GAAP and
    the year's two ranges were skipped for want of a period, and the quarter's
    non-GAAP range was labelled full-year because the footnote marker after it
    ran it into the next heading."""
    got = {(r["scope"], r["basis"]): (r["eps_low"], r["eps_high"])
           for r in parse_guidance(TERADATA_Q2_2026)}
    assert got == {
        ("quarter", "gaap"): (0.27, 0.31),
        ("quarter", "non-gaap"): (0.55, 0.59),
        ("year", "gaap"): (4.43, 4.51),
        ("year", "non-gaap"): (2.65, 2.73),
    }


def test_a_heading_does_not_reach_past_the_list_it_introduces():
    text = ("For the third quarter of 2026: • Revenue of $400 million to $420 million. "
            "The board noted that GAAP diluted EPS is expected to be in the range of $0.27 to $0.31.")
    assert parse_guidance(text) == []


#: Marvell's Q2 fiscal 2027 release (8-K 0001835632-26-000022), as flattened.
_MARVELL_OUTLOOK = (
    "We look forward to showcasing these growth drivers at our Investor Day on October 6, 2026.” "
    "Third Quarter of Fiscal 2027 Financial Outlook • Net revenue is expected to be $3.150 billion "
    "+/- 5%. • GAAP gross margin is expected to be 52.9% to 53.9%. • Diluted weighted-average "
    "shares outstanding are expected to be 921 million. • GAAP diluted net income per share is "
    "expected to be $0.53 +/- $0.05 per share. • Non-GAAP diluted net income per share is expected "
    "to be $1.10 +/- $0.05 per share. GAAP diluted EPS is calculated using basic weighted-average "
    "shares outstanding when there is a GAAP net loss.")


def test_an_untitled_outlook_heading_and_plus_minus_ranges_are_read():
    rows = parse_guidance(_MARVELL_OUTLOOK)
    got = {(r["scope"], r["basis"]): (r["eps_low"], r["eps_high"]) for r in rows}
    assert got == {("quarter", "gaap"): (0.48, 0.58), ("quarter", "non-gaap"): (1.05, 1.15)}


def test_a_quote_does_not_glue_a_result_to_the_next_sentence():
    # Marvell 2026-03-05: the year's reported EPS, then the CEO's forward
    # sentence after a closing quote, was read as full-year guidance of $3.07.
    text = ("We also delivered GAAP EPS of $3.07 and non-GAAP EPS of $2.84, up 81% year-over-year,” "
            "said Matt Murphy, Marvell’s Chairman and CEO. “We expect year-over-year revenue growth "
            "to accelerate each quarter in fiscal 2027.")
    assert parse_guidance(text) == []


# Micron's release, March 2026: a dividend sentence, then the outlook table.
MU_OUTLOOK = (
    "On March 18, 2026, Micron’s Board of Directors declared a quarterly dividend of $0.15 per "
    "share, payable in cash on April 15, 2026, to shareholders of record as of the close of "
    "business on March 30, 2026. 1 Business Outlook The following table presents Micron’s "
    "guidance for the third quarter of 2026: FQ3-26 GAAP (1) Outlook Non-GAAP (2) Outlook "
    "Revenue $33.5 billion ± $750 million $33.5 billion ± $750 million Gross margin "
    "Approximately 81% Approximately 81% Operating expenses Approximately $1.60 billion "
    "Approximately $1.40 billion Diluted earnings per share $18.90 ± $0.40 $19.15 ± $0.40 "
    "Further information regarding Micron’s business outlook is included in the prepared "
    "remarks and slides, which have been posted at investors.micron.com .")


def test_a_two_column_outlook_table_gives_each_column_its_basis():
    rows = sorted(parse_guidance(MU_OUTLOOK), key=lambda r: r["basis"])
    got = [(r["scope"], r["basis"], r["eps_low"], r["eps_high"]) for r in rows]
    assert got == [("quarter", "gaap", 18.5, 19.3), ("quarter", "non-gaap", 18.75, 19.55)]


@pytest.mark.parametrize("text", [
    # The dividend ran into the outlook table and was read as Micron's EPS.
    "On December 17, 2025, Micron’s Board of Directors declared a quarterly dividend of $0.115 "
    "per share, payable on January 14, 2026. 1 Business Outlook Non-GAAP diluted earnings per "
    "share guidance for the second quarter is expected to be strong.",
    "Dividend Declared: $0.66 per share payable December 31; non-GAAP EPS guidance for the full "
    "year is reaffirmed.",
])
def test_a_dividend_is_never_the_guidance(text):
    assert parse_guidance(text) == []


#: Astera Labs' Q2 2026 release (8-K 0001736297-26-000033), as flattened: the
#: non-GAAP heading carries no bullet and runs onto the GAAP EPS bullet.
_ALAB_OUTLOOK = (
    "Third Quarter of Fiscal 2026 Financial Outlook Based on current business trends and conditions, "
    "Astera Labs estimates the following: GAAP Financial Outlook: • Revenue within a range of $540 "
    "million to $560 million • GAAP gross margin of approximately 72% • GAAP diluted net income per "
    "share of approximately $0.87 to $0.92 on weighted-average diluted shares outstanding of "
    "approximately 185 million Non-GAAP Financial Outlook (2) : • Non-GAAP gross margin of "
    "approximately 72% • Non-GAAP dilu ted net income per share of approximately $1.16 to $1.21 on "
    "weighted-average diluted shares outstanding of approximately 185 million _____________ (2) See "
    "“Reconciliation of GAAP to Non-GAAP Outlook” table included below. Earnings Webcast and "
    "Conference Call Astera Labs will host a conference call to review its financial results.")


def test_a_heading_run_onto_the_last_bullet_is_split_off_and_keeps_the_quarter():
    got = {(r["scope"], r["basis"]): (r["eps_low"], r["eps_high"]) for r in parse_guidance(_ALAB_OUTLOOK)}
    assert got == {("quarter", "gaap"): (0.87, 0.92), ("quarter", "non-gaap"): (1.16, 1.21)}


def test_a_year_heading_run_onto_a_bullet_keeps_its_year():
    """Flex's release (8-K 0000866374-26-000009): the full-year heading follows
    the quarter's last bullet, and must not inherit the quarter."""
    text = ("First Quarter Fiscal Year 2027 Guidance: • Adjusted EPS: $0.86 to $0.92*, growth of 24% "
            "at the midpoint • Weighted average shares outstanding: approximately 374 million Fiscal "
            "Year 2027 Guidance † : • Net Sales: $32.3 billion to $33.8 billion • Adjusted EPS: $4.21 to "
            "$4.51*, growth of 32% at the midpoint")
    got = {(r["scope"], r["basis"]): (r["eps_low"], r["eps_high"]) for r in parse_guidance(text)}
    # The quarter's heading names a quarter and a fiscal year, which the parser
    # reads as no period: only the year is read, as before.
    assert got == {("year", "non-gaap"): (4.21, 4.51)}


# ── Portfolio audit, 2 December 2026: eight of sixteen rows were wrong ───────

def _rows(text):
    from src.ingest.eps_guidance import parse_guidance
    return {(r["scope"], r["basis"], r["eps_low"], r["eps_high"]) for r in parse_guidance(text)}


def test_each_eps_phrase_carries_its_own_basis():
    """Vertiv: the first figure is GAAP; "adjusted" belongs to the second."""
    text = ("Expects fourth quarter 2026 diluted EPS of $2.08 and adjusted diluted EPS of $2.25, "
            "each at the midpoint of guidance, an increase of 82% and 65%, respectively, "
            "compared to fourth quarter 2025.")
    assert _rows(text) == {("quarter", "gaap", 2.08, 2.08), ("quarter", "non-gaap", 2.25, 2.25)}


def test_a_gaap_and_a_non_gaap_guidance_heading_each_label_their_range():
    """NetApp's flattened guidance table: the adjustment rows between the two
    ranges are components, not guidance."""
    text = ("Second Quarter Fiscal 2027 GAAP Guidance - Net Income Per Share $1.97 - $2.07 "
            "Adjustments of Specific Items to Net Income Per Share: Amortization of intangible "
            "assets $0.03 Stock-based compensation expense $0.58 Income tax effects ($0.04) "
            "Total Adjustments $0.57 Non-GAAP Guidance - Net Income Per Share $2.54 - $2.64 "
            "Some items may not add or recalculate due to rounding.")
    assert _rows(text) == {("quarter", "gaap", 1.97, 2.07), ("quarter", "non-gaap", 2.54, 2.64)}


def test_a_reported_result_beside_the_word_guidance_is_not_guidance():
    """Viavi: the quarter's actual, "up ... year-over-year", in the same run
    as a sentence about beating guidance."""
    text = ("Non-GAAP diluted EPS of $0.47, up $0.32 or 213.3% year-over-year \u201cFiscal 2027 "
            "is off to a strong start with first quarter performance coming in above the high "
            "end of our guidance.")
    assert _rows(text) == set()


def test_a_figure_far_from_any_eps_phrase_is_not_eps():
    """Marvell's deal slide: "$1B+" of synergies before "non-GAAP EPS"; AMD's
    results table run on after "fourth-quarter outlook"."""
    marvell = ("Line of sight to $1B+ in Revenue $12.6 $5.1 $17.7 run-rate synergies, "
               "Expected to be accretive to Marvell non-GAAP EPS in year one post-close for "
               "the fourth quarter.")
    amd = ("Our fourth-quarter outlook reflects accelerating revenue and earnings growth. "
           "Non-GAAP EPS reconciles below: Revenue ($M) $13,377 $9,246 Up 45% $11,536 Up 16% "
           "Gross profit ($M) $7,210 $4,780 Up 51% Non-GAAP diluted earnings per share "
           "outlook for the fourth quarter is not provided; "
           "operating expenses ($M) $4,378 $3,510 Up 25% $1.46")
    assert _rows(marvell) == set()
    assert not any(r[2] == 1.46 for r in _rows(amd))


def test_a_forecast_that_also_states_its_growth_is_still_guidance():
    text = "For the fourth quarter, the company expects non-GAAP EPS of $1.20 to $1.30, up 10% year-over-year."
    assert _rows(text) == {("quarter", "non-gaap", 1.2, 1.3)}


def test_a_quarter_the_release_reports_is_not_its_guidance():
    """AMD's results paragraph and its results table, in a release whose
    outlook gives no EPS at all; Coherent's results table."""
    prose = ("Third quarter revenue was $13.4 billion, gross margin was 54%, operating income was "
             "$2.8 billion, net income was $2.4 billion and diluted earnings per share was $1.46. "
             "For the fourth quarter of 2026, AMD expects revenue to be approximately $14.6 billion.")
    table = ("Our fourth-quarter outlook reflects accelerating revenue. " + "x " * 250 +
             "Net income ($M) $2,428 $1,243 Up 95% $2,297 Up 6% Diluted earnings per share $1.46 "
             "$0.75 Up 95% $1.38 Up 6% Non-GAAP(*) Quarterly Financial Results Q3'26 Q3'25")
    coherent = ("We expect strong demand into the second quarter. Net Earnings Attributable to "
                "Coherent Corp. $ 385 $ 241 $ 226 59.9 % 70.2 % Diluted Earnings Per Share "
                "$ 1.90 $ 1.19 $ 1.19 $ 0.71 $ 0.71 (1)")
    assert _rows(prose) == set()
    assert _rows(table) == set()
    assert _rows(coherent) == set()


def test_a_basis_named_after_the_phrase_labels_its_own_range():
    """"EPS GAAP $0.81 - $0.85 EPS non-GAAP (1) $1.70 - $1.74" (an outlook table)."""
    text = ("Q2 FY24 Guidance Metrics (ending July 31, 2023) Revenue (in millions) $1,315 - $1,325 "
            "EPS GAAP $0.81 - $0.85 EPS non-GAAP (1) $1.70 - $1.74")
    assert _rows(text) == {("quarter", "gaap", 0.81, 0.85), ("quarter", "non-gaap", 1.7, 1.74)}


def test_a_range_stated_before_per_share_belongs_to_it():
    text = ("Guidance for the fourth quarter of 2026 is revenue of $1,150 million to $1,250 million, "
            "with GAAP net income of $1.82 to $2.19 per diluted share and non-GAAP net income of "
            "$1.89 to $2.25 per diluted share.")
    assert _rows(text) == {("quarter", "gaap", 1.82, 2.19), ("quarter", "non-gaap", 1.89, 2.25)}


def test_a_comparison_figure_is_not_the_guidance():
    a = ("For the full year 2025 we expect Adjusted EPS of $3.90 to $4.10, which includes "
         "approximately $0.45 of tariff impact versus 2024 Adjusted EPS of $4.49.")
    b = "Provides Fiscal 2027 Outlook; Adjusted EPS $1.93, or +6.6%, for the full year."
    c = "Fourth quarter Adjusted Diluted EPS increased to $0.13 from $0.12; we expect growth to continue."
    assert _rows(a) == {("year", "non-gaap", 3.9, 4.1)}
    assert _rows(b) == set()
    assert _rows(c) == set()


def test_a_phrase_restated_as_an_abbreviation_keeps_its_basis():
    text = ("The company now expects Net Sales of $4,195 - $4,220 million and Adjusted Diluted "
            "Earnings per Share (EPS) of $2.90 - $2.95 for the full year 2026.")
    assert _rows(text) == {("year", "non-gaap", 2.9, 2.95)}


def test_a_range_whose_high_end_has_no_dollar_sign_is_whole():
    text = ("Full year 2026 outlook: Adjusted diluted earnings per share $3.27-3.32, "
            "adjusted net income $198-201 million.")
    assert _rows(text) == {("year", "non-gaap", 3.27, 3.32)}


def test_a_per_potential_common_share_table_row_is_read():
    """Ciena's Q4 FY2026 release (8-K of 10 December 2026) states both bases
    only as table rows, "per potential common share", the adjusted one
    qualified in parentheses: neither was read, and its eps_reported stopped
    at Q3."""
    rows = parse_reported(
        "Net Income per Common Share "
        "GAAP diluted net income per potential common share $ 1.47 $ 0.13 $ 5.81 $ 0.85 "
        "Adjusted (non-GAAP) diluted net income per potential common share $ 1.89 $ 0.91 $ 6.98 $ 2.64 "
        "1 Weighted average dilutive potential common shares outstanding"
    )
    assert {(r["basis"], r["eps"]) for r in rows} == {("gaap", 1.47), ("non-gaap", 1.89)}



def test_a_plain_per_common_share_row_is_still_not_a_table_row():
    """Widening the row to every "per common share" moved 1,382 releases'
    figures in the cached corpus, some to a multi-year column or the basic
    row; only Ciena's "per potential common share" is read as a row."""
    assert parse_reported("Diluted net income per common share $ 1.47 $ 0.13 $ 5.81 $ 0.85") == []


def test_an_outlook_table_range_is_not_a_reported_row():
    """GameStop's outlook table: "Adjusted (Non-GAAP) Earnings Per Share
    (diluted)* $1.15 to $1.30" is guidance, and a reported figure is never a
    range."""
    assert parse_reported(
        "Fiscal 2019 Outlook Comparable Store Sales A decline in the low-to-mid single digits "
        "Adjusted (Non-GAAP) Earnings Per Share (diluted)* $1.15 to $1.30 Capital Expenditures $90 million"
    ) == []
    assert parse_reported(
        "Fourth Quarter 2026 Estimated Adjusted (non-GAAP) diluted earnings per share (a)(b)(c) $(0.15) to $0.05"
    ) == []


def test_a_loss_is_negative_however_it_is_printed():
    """487 releases' losses were stored as profits: the bracket before the
    dollar sign was left out, and "net loss per share was $0.12" has none."""
    from src.ingest.eps_guidance import parse_reported

    def eps(text):
        return {r["basis"]: r["eps"] for r in parse_reported(text)}

    assert eps("GAAP net loss per share for the third quarter of 2026 was $0.12 compared to $0.13. Non-GAAP net "
               "loss per share for the third quarter of 2026 was $0.11 compared to $0.12") == {
                   "gaap": -0.12, "non-gaap": -0.11}
    assert eps("Diluted earnings per share ($2.30) ($1.10)") == {"gaap": -2.30}
    assert eps("Diluted earnings per share $ (0.12) $ 0.10") == {"gaap": -0.12}
    # A label that covers both signs leaves the figure's own.
    assert eps("Diluted earnings (loss) and income per share $ 0.42 $ (0.10)") == {"gaap": 0.42}
    assert eps("Diluted earnings per share $ 1.90 $ 1.19") == {"gaap": 1.90}


def test_guidance_for_a_loss_keeps_its_sign_and_both_ends():
    from src.ingest.eps_guidance import parse_guidance

    def rng(text):
        return [(r["eps_low"], r["eps_high"]) for r in parse_guidance(text)]

    assert rng("For the full year 2026 we expect adjusted loss per share of ($5.50) to ($5.00).") == [(-5.5, -5.0)]
    assert rng("For the third quarter we expect non-GAAP net income (loss) per diluted share in the range of "
               "($0.12) to $0.02.") == [(-0.12, 0.02)]
    assert rng("Non-GAAP net loss per share is expected to be between $0.03 and $0.07 for the full year.") == [
        (-0.07, -0.03)]
    assert rng("We expect full year 2026 adjusted EPS of $1.10 -$1.20.") == [(1.10, 1.20)]
    # The size of a charge inside the guidance is not the guidance.
    assert rng("Our full year 2026 GAAP and non-GAAP diluted loss per share guidance includes the impact of "
               "approximately $9.88 due to acquired IPR&D charges.") == []


def test_a_release_with_an_unread_exhibit_is_left_for_the_next_run(monkeypatch):
    from src.ingest import earnings_release, eps_guidance, sec

    monkeypatch.setattr(earnings_release, "exhibit_hrefs", lambda index: ["/a.htm", "/b.htm"])

    def get(url):
        if url.endswith("b.htm"):
            raise OSError("cut")
        return "text"
    monkeypatch.setattr(sec, "get_text", get)
    assert eps_guidance.release_text(1, "0000000001-26-000001") == ""


def test_a_profit_in_a_row_called_net_loss_stays_a_profit():
    """Hippo made $1.78 in a row whose other quarters are in brackets."""
    from src.ingest.eps_guidance import parse_reported

    def eps(text):
        return {r["basis"]: r["eps"] for r in parse_reported(text)}
    assert eps("Net loss per share - diluted $ 0.06 $ (0.01) $ (0.02) $ (0.22)") == {"gaap": 0.06}
    assert eps("Net loss per share attributable to Hippo Diluted $1.71 $(1.76) $(1.64)") == {"gaap": 1.71}
    # No sign anywhere in the row: the label is the only word on it.
    assert eps("Net loss per share, basic and diluted $ 0.02 $ 0.08 $ 0.17 $ 0.25") == {"gaap": -0.02}


# ── The quarter reported, not the one it is compared with ────────────────────

def _eps(text, filed, basis="gaap"):
    from src.ingest.eps_guidance import parse_reported
    return {r["basis"]: r["eps"] for r in parse_reported(text, filed=filed)}.get(basis)


def test_a_comparison_figure_is_not_the_result():
    """Silvaco and Owlet: the table loop read last year's quarter out of prose."""
    assert _eps("GAAP basic and diluted net loss per share of $(0.67), compared to GAAP basic and "
                "diluted net income per share of $0.07 in Q1 2024.", "2025-05-07") == -0.67
    assert _eps("Net loss per share was compared to net loss per share of $0.61 for the third "
                "quarter of 2024.", "2025-11-13") is None


def test_a_figure_dated_last_year_is_not_the_result():
    """Hyperion DeFi's FY'24 loss, ADM's 3Q24, Castle's same period in 2025."""
    assert _eps("Net Loss per Share - Basic and Diluted of ($59.81) in FY'24 compares to ($9.40) in "
                "FY'25,", "2026-03-26") is None
    assert _eps("In 3Q24, earnings before income taxes were $108 million and EPS was $0.04.",
                "2025-11-04") is None
    assert _eps("Adjusted Net Loss per Share, Basic and Diluted, of $0.20, for the same period in "
                "2025.", "2026-05-06", "non-gaap") is None


def test_the_year_just_ended_is_still_a_result_in_february():
    assert _eps("Diluted earnings per share of $1.25 for the fourth quarter of 2025.", "2026-02-10") == 1.25
    assert _eps("Diluted earnings per share of $1.25 for the first quarter of fiscal 2026.", "2026-05-10") == 1.25


def test_a_table_printing_the_older_year_first_is_read_from_its_second_column():
    """Alphabet and Rivian."""
    head = "Quarter Ended December 31, Year Ended December 31, 2023 2024 2023 2024 Revenues $ 86,310 $ 96,469 "
    assert _eps(head + "Diluted net income per share $ 1.64 $ 2.15 $ 5.80 $ 8.04 Number", "2025-02-04") == 2.15
    assert _eps(head + "Net loss per share, basic and diluted $ (1.58) $ (0.70) $ (5.74) $ (4.69) W",
                "2025-02-20") == -0.70


def test_a_table_printing_the_newer_year_first_is_read_from_its_first_column():
    head = "Three Months Ended September 30, 2025 2024 Revenues $ 900 $ 800 "
    assert _eps(head + "Diluted net income per share $ 0.90 $ 0.81 Number", "2025-10-29") == 0.90


def test_a_first_cell_without_a_dollar_sign_is_still_the_first_cell():
    """MicroVision."""
    assert _eps("Net loss per share - basic and diluted (0.05 ) $ (0.07 ) $ (0.22 ) $ (0.32 ) Weighted",
                "2025-11-12") == -0.05


def test_a_new_item_after_a_comparison_is_the_result():
    """Pathward, AdvanSix, FTI, Allegion, Sonoco and Spero: what precedes the
    figure's own label belongs to the item before it."""
    for text, want in (
        ("an increase of 14% compared to Q2 FY 2024 Diluted Earnings Per Share $3.11 in", 3.11),
        ("up 12% versus prior year 1Q25 Earnings Per Share of $0.86; Adjusted", 0.86),
        ("up 3.3%, compared to the prior-year quarter Earnings per share of $2.60 increased 41%", 2.60),
        ("(vs. the third quarter of 2024, unless noted) ▪ Net earnings per share (EPS) of $2.18, up 9.5%", 2.18),
        ("$91 million in the same period in 2024, and diluted earnings per share of $4.96; $425 million", 4.96),
        ("for the first quarter of 2024, or a diluted net loss per share of common stock of $(0.25) and "
         "$(0.24), respectively.", -0.25)):
        assert _eps(text, "2025-05-13") == want, text


def test_a_heading_that_does_not_fit_the_row_does_not_swap_its_columns():
    """Array Digital's change column, and a "Q3 2024 Q3 2023" heading nearer by."""
    head = "2024 2025 2024 2025 Revenues "
    assert _eps(head + "Diluted earnings per share $ 0.36 $ 0.20 81 % $ 0.57 $ 0.40 41 %", "2025-08-11") == 0.36
    assert _eps(head + "Q3 2024 Q3 2023 2024 2023 GAAP diluted earnings per share (EPS) $0.90 $0.46 $2.67 "
                "$1.65 Excl", "2024-10-25") == 0.90


def test_the_next_sentences_period_does_not_date_this_figure():
    """Tejon Ranch."""
    assert _eps("net income per share attributable to common stockholders, basic and diluted, of $0.06. In the "
                "third quarter of 2024, the Company", "2025-11-06") == 0.06


def test_a_whole_years_figure_is_not_the_quarters():
    """Appian and TJX."""
    assert _eps("Non-GAAP net loss per share was $(0.35) for the full year 2024, compared to the",
                "2025-02-19", "non-gaap") is None
    assert _eps("increased 13% versus full year Fiscal 2024 adjusted diluted earnings per share of $3.76, which "
                "excluded", "2025-02-26", "non-gaap") is None


def test_a_figure_risen_to_after_a_comparison_is_the_result():
    """FIS and LCNB."""
    assert _eps("Adjusted net earnings were $643 million, and Adjusted EPS increased by 11% as compared to the "
                "prior-year period to $1.21 per diluted share.", "2025-05-06", "non-gaap") == 1.21
    assert _eps("Net earnings per share improved 58.1% from Q3 2024 to $0.49 per diluted share for Q3 2025",
                "2025-10-22") == 0.49


def test_the_next_sections_heading_does_not_make_a_quarter_a_year():
    """Franklin Electric, Boston Beer and Guidewire."""
    assert _eps("GAAP fully diluted earnings per share (EPS) was $0.72 Full Year 2024 Highlights", "2025-02-18") == 0.72
    assert _eps("Diluted income per share of $4.25 Year-to-date 2025 Summary:", "2025-10-23") == 4.25
    assert _eps("GAAP diluted net income per share was $0.36 for the first quarter of fiscal year 2026.",
                "2025-12-03") == 0.36


def test_an_outlook_range_printed_with_a_hyphen_is_not_a_result():
    """Republic Services."""
    assert _eps("Adjusted diluted earnings per share $ 7.23 - 7.28 We believe", "2026-08-06", "non-gaap") is None


def test_a_change_column_means_this_period_comes_first():
    """Finance of America."""
    assert _eps("2025 2026 Revenue Basic earnings per share $ 0.10 $ 1.93 (95) % $ 3.16 (97) %", "2026-08-04") == 0.10


@pytest.mark.parametrize("text, filed", [
    ("adjusted diluted earnings per share 1 in 2025 were $9.11. Highlights from the fourth quarter", "2026-02-10"),
    ("Adjusted diluted earnings per share were $12.77 in 2023. The Company repurchased 5.1", "2025-03-27"),
    ("For the first six months of 2024, adjusted diluted earnings per share increased 20% to $3.95.", "2024-08-01"),
    ("Full year sales were $9 billion. Adjusted diluted earnings per share was $15.51, up 9% versus prior year", "2025-02-06"),
    ("Comparable EPS (Non-GAAP) Grew 4% to $3.00 Cash Flow from Operations was $7.4 Billion for the Full Year;", "2026-02-10"),
])
def test_an_adjusted_figure_for_more_than_the_quarter_is_not_the_quarters(text, filed):
    """Saia, Lululemon, Patrick, Linde and Coca-Cola: a year's figure stood beside one quarter."""
    assert "non-gaap" not in {r["basis"] for r in parse_reported(text, filed)}


@pytest.mark.parametrize("text", [
    "Non-GAAP Diluted Earnings Per Share $9.15 - $9.45 $9.10 - $9.40 Growth Rate",
    "Non-GAAP Earnings Per Share (1) $3.83 $4.01 - $4.15 5% - 8%",
    "Adjusted diluted earnings per share (Non-GAAP) $ 10.01 9% to 10% (a) In Adjusted EBIT",
    "Non-GAAP diluted earnings per share of $2.00, plus or minus 25 cents",
    "non-GAAP diluted income per share of between $3.13 and $3.24. Full Year 2025",
    "Diluted Earnings Per Share - Adjusted (non-GAAP) $ 3.74 to 3.81 $ 3.53",
])
def test_an_outlooks_figures_are_not_results(text):
    assert not parse_reported(text, "2026-02-10")


@pytest.mark.parametrize("text, basis, want", [
    ("Non-GAAP Adjusted Net Income per Share - Diluted for the second quarter of 2026 increased $0.60, or 29.3%, "
     "to $2.65 from $2.05. Non-GAAP Adjusted Net Income per Share - Diluted $ 2.65 $ 2.05", "non-gaap", 2.65),
    ("in the first quarter of fiscal 2025. Non-GAAP diluted net income per share was $2.23, compared to", "non-gaap", 2.23),
    ("Full year sales rose. Adjusted diluted earnings per share of $2.66 decreased 11% year to year for the fourth quarter",
     "non-gaap", 2.66),
    ("Third Quarter GAAP Diluted Earnings Per Share were $2.42 in 2026 vs. $2.35 in 2025", "gaap", 2.42),
    ("Net loss per share - basic and diluted $ (0.02 ) $ (0.01 ) $ (0.03 ) for the year ended", "gaap", -0.02),
])
def test_the_quarters_own_figure_survives(text, basis, want):
    """Omnicom, Workday, Insight, Ameren and Jones Soda."""
    assert {r["basis"]: r["eps"] for r in parse_reported(text, "2026-02-10" if "2026" in text else "2025-05-22")}.get(basis) == want


def test_book_value_per_share_is_not_the_earnings_row_before_it():
    """HBT Financial's adjusted EPS was stored as $17.86."""
    text = "Adjusted earnings per share - diluted (1) 0.61 0.62 0.57 Book value per share $ 17.86 $ 17.26"
    assert not parse_reported(text, "2025-04-21")


def test_a_bracketed_aside_about_investment_income_is_not_a_loss():
    """Blackstone Secured Lending's dividend coverage was stored as a loss of $0.75."""
    text = "Dividend coverage is calculated as 2Q'26 net investment income per share ($0.75) divided by 2Q'26 regular dividend"
    assert not parse_reported(text, "2026-08-06")


def test_a_figure_the_release_gives_to_the_year_is_not_read_from_a_table_either():
    """Saia's $9.11, and KBR's quarter told apart from the year to date."""
    said = ("Excluding a gain recorded in the third quarter of 2025, adjusted diluted earnings per share in 2025 were $9.11. "
            "Adjusted diluted earnings per share (Non-GAAP) $ 9.11 $ 13.51 Operating")
    assert not parse_reported(said, "2026-02-10")
    kbr = ("Third Quarter Fiscal 2026 Results Adjusted EPS of $1.12, up 10%. " + "Backlog rose. " * 60
           + "Year-to-date bookings were strong. Adjusted earnings per share were $1.12, up 10% or $0.10")
    assert [r["eps"] for r in parse_reported(kbr, "2026-10-29")] == [1.12]

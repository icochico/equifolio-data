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

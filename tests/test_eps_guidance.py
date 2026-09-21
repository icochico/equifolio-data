"""EPS guidance read from a company's own earnings release."""
import pytest

from src.ingest.eps_guidance import midpoint, parse_guidance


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

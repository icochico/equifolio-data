"""Business description and headcount extracted from the 10-K."""
from __future__ import annotations

from src.ingest.company_narrative import (
    MIN_SECTION,
    extract_business,
    extract_employees,
    strip_html,
)


def _filing(section_body: str, *, heading: str = "Item 1. Business",
            contents: bool = True) -> str:
    toc = ("Table of Contents PART I Item 1. Business 3 Item 1A. Risk Factors 14 "
           if contents else "")
    return strip_html(
        f"<html><style>p{{color:red}}</style><body><p>{toc}</p>"
        f"<h1>{heading}</h1><p>{section_body}</p>"
        f"<h1>Item 1A. Risk Factors</h1><p>Many risks apply.</p></body></html>")


def test_markup_and_entities_become_readable_text():
    out = strip_html("<p>The Company&#8217;s widgets&nbsp;&amp; gadgets.</p>")
    assert out == "The Company’s widgets & gadgets."


def test_script_and_style_bodies_are_not_prose():
    """Left in, they land mid-sentence in the description."""
    out = strip_html("<style>a{b:c}</style><script>var x=1;</script><p>Real text.</p>")
    assert out == "Real text."


def test_the_contents_entry_is_not_the_section():
    """A contents line is followed immediately by the next contents line, so the
    length floor is what tells them apart."""
    body = "X" * (MIN_SECTION + 100)
    assert extract_business(_filing(body)).startswith("X")


def test_a_filing_with_only_a_contents_entry_yields_nothing():
    text = strip_html("<p>Item 1. Business 3 Item 1A. Risk Factors 14</p>")
    assert extract_business(text) == ""


def test_a_heading_without_the_word_business_still_works():
    """Microsoft's section is headed 'PART I Item 1' and opens on
    forward-looking statements."""
    body = "Our business is described here. " + "Y" * MIN_SECTION
    out = extract_business(_filing(body, heading="PART I Item 1", contents=False))
    assert out.startswith("Our business is described here.")


def test_the_description_is_cut_at_a_sentence_not_mid_word():
    body = ("First sentence here. " * 200)
    out = extract_business(_filing(body))
    assert out.endswith(".")
    assert not out.endswith("Firs")


def test_headcount_reads_the_noun_form():
    assert extract_employees("had approximately 166,000 full-time equivalent employees.") == 166000


def test_headcount_reads_the_verb_form():
    """Filers split about evenly between the two, and matching one loses the
    other — Microsoft states 'we employed 223,000 people'."""
    assert extract_employees("we employed 223,000 people worldwide") == 223000


def test_filers_do_not_agree_on_the_noun():
    """Walmart has associates, Exxon a workforce, banks colleagues."""
    assert extract_employees("2.1 million associates") == 2_100_000
    assert extract_employees("about 69,700 colleagues") == 69700


def test_a_small_number_beside_the_word_is_not_a_workforce():
    """A bare figure under 100 next to 'employees' is a percentage or a footnote
    far more often than a headcount, and the maximum rule would let it win."""
    assert extract_employees("12 employees") is None
    assert extract_employees("Of these, 40 employees. We had 5,200 employees.") == 5200


def test_an_absurd_figure_is_rejected():
    """A currency amount that happens to precede the word is not a headcount."""
    assert extract_employees("$12,000,000,000 employees") is None


def test_no_headcount_is_absent_not_zero():
    """Exxon's 10-K states no company-wide total. Zero would be a claim."""
    assert extract_employees("Our workforce is diverse and global.") is None

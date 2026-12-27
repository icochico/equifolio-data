"""Business description and headcount extracted from the 10-K."""
from __future__ import annotations

import pytest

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


def test_a_heading_split_inside_a_word_is_still_the_section():
    """Styled spans leave a space inside a word: NetScout's heading reads
    "Ite m 1. Business", and only its contents entry matched."""
    body = "Overview NetScout is an industry leader in network observability. " * 30
    text = strip_html(
        "<p>Table of Contents PART I Item 1. Business 4 Item 1A. Risk Factors 16 </p>"
        f"<p>PA RT I Ite m 1. Busi ness</p><p>{body}</p>"
        "<p>Ite m 1A. Risk Fac tors</p><p>Many risks apply.</p>")
    out = extract_business(text, limit=5_000)
    assert out.startswith("Overview NetScout")
    assert "Many risks" not in out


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


def test_a_recent_ipo_is_described_by_its_prospectus_summary():
    from src.ingest.company_narrative import extract_prospectus_business
    body = ("x " * 200 + "Our Mission Our mission is to make life multiplanetary. We design, manufacture "
            "and launch advanced rockets and spacecraft, and operate Starlink, a satellite broadband "
            "network serving millions of customers. " * 4)
    text = ("TABLE OF CONTENTS PROSPECTUS SUMMARY 1 RISK FACTORS 20 " + "filler " * 400
            + "PROSPECTUS SUMMARY This summary highlights information contained elsewhere in this "
            "prospectus. " + body)
    got = extract_prospectus_business(text)
    assert got.startswith("Our Mission") and "launch advanced rockets" in got
    assert extract_prospectus_business("no summary here") == ""


def test_a_contents_page_is_not_the_business():
    from src.ingest.company_narrative import extract_business
    toc = ("Item 1. Business 3 Item 1 A . Unresolved Staff Comments 32 Item 1C . Cybersecurity 32 "
           "Item 2. Properties 34 Item 3. Legal Proceedings 36 Item 4. Mine Safety 36 " + "x " * 900)
    real = "Item 1. Business We deliver packages overnight across 220 countries. " + "Our network. " * 200
    got = extract_business(toc + real + " Item 1A. Risk Factors")
    assert got.startswith("We deliver packages")


def test_a_corporate_structure_opening_gives_way_to_the_overview():
    from src.ingest.company_narrative import skip_corporate_preamble
    body = ("Inception and Organization Fluence Energy, Inc., a Delaware corporation (the "
            "“Company”), was initially formed on June 21, 2021 and completed its initial public "
            "offering (the “IPO”) on November 1, 2021. Fluence Energy, LLC was formed on June 30, "
            "2017 as a joint venture between Siemens Industry and AES Grid Stability. As the sole "
            "managing member of Fluence Energy, LLC, the Company records a non-controlling "
            "interest. Overview Fluence is a global market leader delivering intelligent energy "
            "storage and optimization software for renewables and storage.")
    assert skip_corporate_preamble(body).startswith("Overview Fluence is a global market leader")


def test_an_opening_that_is_the_business_is_kept():
    from src.ingest.company_narrative import skip_corporate_preamble
    body = ("We design and sell semiconductors for data centers. Our products include GPUs and "
            "networking. Overview of our segments: Compute and Networking, Graphics.")
    assert skip_corporate_preamble(body) == body
    spac = ("We are a blank check company incorporated as a Delaware corporation for the purpose "
            "of effecting a merger. We completed our initial public offering in 2021.")
    assert skip_corporate_preamble(spac) == spac


def test_peer_matching_reads_past_the_opening_pitch(tmp_path):
    """Cerebras' prospectus opens with 1,400 characters about speed; the words
    that say what it sells come after, so matching reads further than display."""
    from src.ingest import company_narrative as cn

    pitch = "We are building the fastest infrastructure. Speed unlocks value. " * 30
    products = "Our wafer-scale engine processors power AI systems and an inference cloud. " * 20
    body = "PROSPECTUS SUMMARY This summary highlights information. Overview " + pitch + products
    d = tmp_path / "dt=2026-05-14"
    d.mkdir()
    (d / "CBRS.txt").write_text("2021728\t0001628280-26-035214\t2026-05-14\t424B4\n" + body)
    row = cn.CompanyNarrativeScraper({"CBRS": 2021728}, data_dir=tmp_path).parse(d).row(0, named=True)
    assert len(row["description"]) <= cn.MAX_DESCRIPTION
    assert "wafer-scale" not in row["description"]
    assert "wafer-scale" in row["business_text"]


def test_customer_passages_keep_room_for_competitors():
    from src.ingest.company_narrative import extract_customers

    sells = "Our customers include cloud providers and public agencies in many countries. "
    rivals = "We compete with Advanced Micro Devices and with large cloud companies. "
    law = "A lawsuit by a customer over privacy could lead to damages and other relief. "
    other = "The weather in the valley was pleasant during most of the fiscal year too. "
    text = "Item 1. Business " + other + law + sells * 200 + rivals + " Item 1A. Risk Factors"
    got = extract_customers(text)
    assert got.startswith("Our customers include") and got.endswith("large cloud companies.")
    assert "lawsuit" not in got and "weather" not in got and len(got) < 9_100


def test_moat_text_is_strengths_then_threats():
    from src.ingest.company_narrative import extract_moat

    filler = "The weather in the valley was pleasant during most of the fiscal year too. "
    guard = "Our proprietary software and installed base of developers set our platform apart. "
    threat = "Some large customers may develop their own chips and stop purchasing from us. "
    holders = "Our stock price may fall if competitors announce better quarterly results first. "
    text = ("Item 1A. Risk Factors 12 Item 1B. Unresolved Staff Comments 30 "
            "Item 1. Business " + guard + filler * 30 +
            "Item 1A. Risk Factors " + threat.replace("develop their", "design their") + holders + filler * 30 +
            "Item 1B. Unresolved Staff Comments None.")
    strengths, threats = extract_moat(text).split("\n\n")
    assert strengths.startswith("Our proprietary software") and "weather" not in strengths
    assert "design their own chips" in threats and "stock price" not in threats


def test_turnover_is_the_workforces():
    from src.ingest.company_narrative import extract_turnover

    assert extract_turnover("In fiscal year 2026, our turnover rate was 3.7 percent.") == 0.037
    assert extract_turnover("Our voluntary attrition was approximately 8%.") == 0.08
    assert extract_turnover("Inventory turnover was 12% higher.") is None
    assert extract_turnover("Portfolio turnover of 30%.") is None
    assert extract_turnover("We experienced a 3.9% turnover rate in 2025 compared to 6.8% in 2024.") == 0.039
    assert extract_turnover("fines of up to 2% of our total worldwide annual turnover or 4% of it") is None
    assert extract_turnover("turnover among our leadership group was 10% in the year") is None


def test_a_mention_of_the_risk_factors_does_not_end_the_business():
    from src.ingest.company_narrative import business_section

    body = "We make chips for data centers and sell them to cloud companies. " * 30
    text = f"Item 1. Business {body} Refer to “Item 1A. Risk Factors” for more. Our turnover rate was 4%. Item 1A. Risk Factors"
    assert business_section(text).endswith("Our turnover rate was 4%.")


def test_an_unchanged_annual_report_is_not_downloaded_again(monkeypatch, tmp_path):
    from src.ingest import company_narrative as cn

    acc = ["0000000001-26-000001"]
    monkeypatch.setattr(cn.sec, "submissions", lambda cik, max_age_hours=0: {"filings": {"recent": {
        "form": ["8-K", "10-K"], "accessionNumber": ["x", acc[0]], "filingDate": ["2026-05-01", "2026-02-01"],
        "primaryDocument": ["x.htm", "k.htm"], "reportDate": ["", ""]}}})
    asked = []
    monkeypatch.setattr(cn.sec, "get_text", lambda url: asked.append(url) or "<p>Report</p>")
    # Two tickers of one company, then the next week.
    for day in ("2026-12-13", "2026-12-20"):
        d = cn.CompanyNarrativeScraper({"BRK-A": 1, "BRK-B": 1}, data_dir=tmp_path).fetch(day)
        assert sorted(f.name for f in d.glob("*.txt")) == ["BRK-A.txt", "BRK-B.txt"]
    assert len(asked) == 1
    acc[0] = "0000000001-27-000001"          # a new report is
    cn.CompanyNarrativeScraper({"BRK-A": 1}, data_dir=tmp_path).fetch("2026-12-27")
    assert len(asked) == 2


def test_a_company_states_its_own_headcount():
    from src.ingest.company_narrative import extract_employees as n

    # Each is a real 10-K's, with the figure once served beside it.
    assert n("We serve plans providing coverage to more than 3,300,000 employees. As of December 31, 2025, we "
             "employed approximately 19,700 people across the globe.") == 19_700
    assert n("costs of 1,430,136 Workforce-related costs. Flowers and its subsidiaries had approximately 10,300 "
             "employees located throughout the U.S.") == 10_300
    assert n("operates in more than 100 countries with a workforce of approximately 109,000 people") == 109_000
    assert n("the Company terminated approximately 1,760 employees. As of August 4, 2026, we had approximately "
             "23,300 regular full-time employees") == 23_300
    assert n("This total included 53,859 full-time and 1,474 part-time employees") == 55_333
    assert n("Boeing’s total workforce was approximately 182,000 with 14% outside the U.S. Approximately 72,000 "
             "employees, or 40%, were union represented. Spirit employs approximately 15,000 people.") == 182_000
    assert n("an employer of choice for our approximately 62,000 associates") == 62_000
    assert n("the IBM 2014 Employees Stock Purchase Plan") is None


@pytest.mark.parametrize("text, n", [
    ("Our global team of associates consisted of approximately 67,000 persons.", 67000),
    ("A team of more than 340 full-time team members. As of December 31, 2025, we employed o ver 1,700 full-time "
     "team members, all in the United States.", 1700),
    ("Region Number of Employees(1) Full-time Equivalent Positions(2) U.S. 13,879 13,687 Non-U.S. 22,945 22,920 "
     "Total 36,824 36,607", 36824),
    ("Total worldwide employment at the end of 2025 was approximately 25,430 employees in 23 countries.", 25430),
    ("We have approximately 1,800 employees who are represented by unions and covered by collective bargaining "
     "agreements and approximately 26,700 employees who are not represented by unions.", 28500),
    ("As of July 31, 2026, the Company h ad approximately 15,500 full time employees.", 15500),
    ("At December 31, 2025, Unisys employed approximately 15,000 professionals across the globe.", 15000),
    ("Outcomes aligned to client needs. With approximately 7,500 employees and a presence in 20 countries.", 7500),
    ("Policies were sold to 795 business clients with 22,515 employees.", None),
    ("As of December 31, 2025, we had 748,796 persons who purchased directly from the company.", None),
    ("As of December 31, 2025, the Company had 255,160 awarded and unvested RSUs to employees and directors.", None),
    ("We had approximately 114,000 active associates and preferred customer positions held.", None),
    ("The county has a workforce of approximately 400,000 with strengths in manufacturing.", None),
])
def test_a_headcount_is_read_in_the_ways_large_employers_state_it(text, n):
    assert extract_employees(text) == n


def test_a_reference_to_the_summary_is_not_the_summary():
    from src.ingest.company_narrative import extract_prospectus_business
    body = "Our Company Quantum computing is moving from research to early commercial adoption. " * 8
    text = ("TABLE OF CONTENTS PROSPECTUS SUMMARY 10 PROSPECTUS SUMMARY This summary highlights "
            "information. " + body + " See “Prospectus Summary—Recent Developments.” " + "Tax. " * 2000)
    assert extract_prospectus_business(text).startswith("Our Company Quantum computing")

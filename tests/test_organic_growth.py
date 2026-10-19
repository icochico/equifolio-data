"""Organic revenue growth as companies state it in their earnings releases."""
from __future__ import annotations

from datetime import date

from src.ingest.organic_growth import extract, parse, release_period_end


def _one(text):
    got = parse(text)
    assert got, f"nothing read from: {text}"
    return got[0]


def test_prose_increases():
    # Roper 0000882835-24-000002; ITW 0000049826-18-000003; Carrier 0001783180-26-000030
    assert _one("• Revenue increased 13% to $1.61 billion; organic revenue increased 8% • GAAP DEPS")["value_pct"] == 8.0
    assert _one("Fourth-quarter revenue grew 7% to $3.6 billion as organic revenue increased 4% and "
                "foreign currency translation increased revenue by 3%.")["value_pct"] == 4.0
    assert _one("Organic sales increased 3% and foreign currency translation was a tailwind of 1%.")["value_pct"] == 3.0


def test_growth_of_and_was():
    # AMETEK 0001193125-19-206563; Haemonetics 0000313143-26-000118; Parsons 0001564590-22-036204
    assert _one("up 7% over the second quarter of 2018, with organic sales growth of 3%. Operating")["value_pct"] == 3.0
    assert _one("First quarter organic revenue growth was 5.9% compared with the same period of fiscal 2026.")["value_pct"] == 5.9
    assert _one("Revenue increases 19% year-over-year to $1,134 million, includes organic growth of 11% ▪")["value_pct"] == 11.0


def test_footnote_markers_and_table_rows():
    # The Baldwin Group 0001781755-26-000047; Colgate 0000021665-26-000041
    assert _one("• Organic revenue growth (4) of 2% year-over-year • CAC Group")["value_pct"] == 2.0
    assert _one("2026 2025 Change Organic Sales Growth +2.4 % Base Business EPS")["value_pct"] == 2.4


def test_declines_are_negative():
    # Snap-on 0000105770-23-000043; Estee Lauder 0001001250-24-000112
    assert _one("• Net sales of $753.8 million declined 2.3%; organic net sales declined 2.5%. •")["value_pct"] == -2.5
    assert _one("Organic net sales decreased 2%, primarily reflecting ongoing softness")["value_pct"] == -2.0
    assert _one("Components of Net Sales: Organic Sales Growth (6.1)% (2.0)%")["value_pct"] == -6.1


def test_a_growth_decline_header_does_not_flip_a_positive_figure():
    assert _one("Organic net sales growth (decline) 4.0 % (16.2)%")["value_pct"] == 4.0
    assert _one("Organic net sales growth (decline) (16.2)% 4.0 %")["value_pct"] == -16.2


def test_targets_and_ranges_are_outlooks_not_results():
    # 0001628280-25-047661; 0001764046-25-000010; 0001024478-22-000036
    assert parse("• Raising full-year sales and EPS guidance: ◦ Reported sales growth to 27% to 28%; "
                 "Organic sales growth to 10% to 11% ◦ Reported EPS") == []
    assert parse("2025 Outlook Organic ACV 1.0% to 2.0% Recurring Organic Revenue Growth (1) 3% to 5%") == []
    assert parse("We now expect organic revenue growth of 4% for the full year.") == []
    assert parse("Updates fiscal 2022 reported sales growth guidance to 11% - 15%; organic sales growth to 10% - 14%") == []


def test_unrelated_figures_far_from_the_words_are_not_read():
    # Otis 0001781335-25-000046: the 4% belongs to the maintenance portfolio.
    assert parse("Our Service flywheel generated our highest organic sales growth and operating profit "
                 "margin expansion this year with our industry leading maintenance portfolio growing 4%") == []
    assert parse("We define organic revenue growth as total revenue growth excluding acquisitions.") == []


def test_the_scope_is_the_period_named_last_before_the_figure():
    # Lincoln Electric 0000059527-26-000003: the headline names both, the bullet is the quarter.
    q = _one("REPORTS FOURTH QUARTER AND FULL YEAR 2025 RESULTS Fourth Quarter 2025 Highlights "
             "◾ Net sales increase 5.5% to $1,079 million; organic sales increase 2.5%")
    assert (q["scope"], q["value_pct"]) == ("quarterly", 2.5)
    y = _one("reported net sales of $15.61 billion for its fiscal year ended June 30, 2024, a decrease "
             "of 2% from $15.91 billion in the prior year. Organic net sales decreased 2%, primarily")
    assert y["scope"] == "annual"


def test_the_words_hold_the_printed_number():
    got = _one("Organic sales increased 3% and foreign currency translation was a tailwind of 1%.")
    assert "Organic sales increased 3%" in got["words"]


def test_release_period_end_is_the_quarter_just_ended():
    ends = [date(2026, 3, 31), date(2026, 6, 30)]
    assert release_period_end("quarterly", ends, date(2026, 7, 28)) == date(2026, 6, 30)


def test_a_fourth_quarter_release_is_dated_past_the_last_filed_quarter():
    # Filed 10 February, before the 10-K: the last filed quarter is September.
    ends = [date(2025, 6, 30), date(2025, 9, 30)]
    assert release_period_end("quarterly", ends, date(2026, 2, 10)) == date(2025, 12, 31)
    assert release_period_end("annual", [date(2024, 12, 31)], date(2026, 2, 10)) == date(2025, 12, 31)


def test_release_period_end_needs_a_filed_period():
    assert release_period_end("quarterly", [], date(2026, 2, 10)) is None


def test_extract_keeps_the_first_figure_per_scope_and_drops_implausible_ones():
    text = ("Fourth quarter organic revenue increased 4% ... "
            "For the full year, organic revenue increased 6% ... Segment A organic revenue increased 9%")
    rows, refused = extract(text, filed=date(2026, 2, 10), quarter_ends=[date(2025, 9, 30)],
                            annual_ends=[date(2024, 12, 31)])
    assert {(r["period_type"], r["value_pct"], r["period_end"]) for r in rows} == {
        ("quarterly", 4.0, "2025-12-31"), ("annual", 6.0, "2025-12-31")}
    rows, refused = extract("organic revenue increased 250%", filed=date(2026, 2, 10),
                            quarter_ends=[date(2025, 9, 30)], annual_ends=[])
    assert rows == [] and refused["implausible"] == 1


def test_extract_refuses_a_figure_it_cannot_date():
    rows, refused = extract("organic revenue increased 4%", filed=date(2026, 2, 10),
                            quarter_ends=[], annual_ends=[])
    assert rows == [] and refused["no_period"] == 1


# Defects the corpus check found (accession in each comment).
def test_lower_and_negative_are_declines():
    # 0000950170-25-023731; 0000082811-19-000097
    assert _one("driven by lower core organic sales of 8.8% and commodity deflation of 3.1%")["value_pct"] == -8.8
    assert _one("The result was a negative organic sales growth rate of 2.2%")["value_pct"] == -2.2
    assert _one("organic revenue decl ined 23.8% (organic revenue defined as")["value_pct"] == -23.8


def test_a_range_in_a_table_is_not_a_negative_figure():
    # 0000031791-26-000003: "6-8%" read as -8.
    assert parse("5-year avg. organic growth Reproductive Health 6-8% 9-11% 9-11% 2-4% ~20%") == []


def test_another_figure_or_a_name_between_words_and_number_is_not_read():
    # 0001193125-26-285420; 0001193125-26-053039; 0001740332-25-000017; 0001289419-24-000012
    assert parse("We delivered 20% sales growth, 9% of that was organic growth, and 12% adjusted EBITDA growth.") == []
    assert parse("a 14.0% decline in core organic net sales as well as commodity deflation of 1.9%, partially") == []
    assert parse("Organic growth in the e-commerce channel was 15% in the first quarter 2025") == []
    assert parse("Full-Year 2023 Organic Revenue Drivers Morningstar Data (+10.3%) and Morningstar Direct (+9.2%)") == []
    assert parse("Organic Revenue (1) $ 71,289 $ 70,774 0.7 % $ 294,145 $ 279,268 5.3 %") == []


def test_a_table_broken_out_by_region_is_not_the_company():
    # 0001579241-20-000059 (Allegion): the first row is the Americas.
    assert parse("RECONCILIATION OF GAAP TO NON-GAAP REVENUE BY REGION (In millions) Americas Revenue growth (GAAP) (12.0) % "
                 "Organic growth (non-GAAP) (18.1) % 3.3 %") == []


def test_a_part_of_the_company_is_not_the_company():
    # HEICO 0000046619-22-000006; PAR 0000708821-25-000065; SPX 0000088205-25-000035;
    # TE 0001558370-23-006746 (a forward-looking reconciliation)
    assert parse("strong quarterly organic net sales growth of 48% for our commercial aerospace parts and services.") == []
    assert parse("Annual Recurring Revenue (ARR) (1) grew to $282.1 million - total growth of 52% inclusive of organic growth of 18% from $185.7 million reported in Q1") == []
    assert parse("HVAC Detection & Measurement Consolidated Net Revenue Growth (Decline) 6.8 % (2.0) % 3.7 % "
                 "Organic Revenue Growth (Decline) 4.4 % (6.9) % 0.4 %") == []
    assert parse("Reconciliation of Forward-Looking Non-GAAP Financial Measures 28 Net sales growth (decline) (2.4) % "
                 "Organic net sales growth (decline) (2) (2.0) % Effective tax rate") == []
    assert _one("Organic sales increased 3% for the quarter and 4% in the prior year")["value_pct"] == 3.0


def test_corpus_round_two():
    # Cboe 0001558370-18-000549; PepsiCo 0000077476-24-000010; IDEX 0000832101-18-000007;
    # Omnicom-style 0000310764-18-000006; Marsh 0001193125-23-264115; Hain/Cannae 0000950170-25-030848
    assert _one("Organic Net Revenue up 8 Percent for the Quarter and 9 Percent for the Year")["scope"] == "quarterly"
    assert _one("strong organic sales growth of 8% for the fourth quarter and 7% for the full year")["scope"] == "quarterly"
    assert _one("Fourth Quarter Full-Year Organic revenue growth 4.5% 9.5%")["scope"] == "quarterly"
    assert parse("Change in organic net sales 7 % 11 % 12 % 9 % 6 % 8 % 4 % 6 %") == []
    assert parse("core brokerage and risk management segments combined posted 22% reported revenue growth, "
                 "10.5% organic revenue growth, a 15.5% reported net earnings margin") == []
    assert parse("Q4 2024 Consumer Payments Business Payments Total Company Revenue Growth (7%) 76% 3% "
                 "Organic Revenue Growth (7%) 76% 3%") == []
    assert parse("United States based organic net sales decreased by 6% year - to - date") == []
    assert parse("Full Year Indication Organic sales growth Around 1% Tax rate Around 28%") == []
    assert parse("Annualized long-term organic growth rate (1) (3.1 %) (10.1 %) 0.2 %") == []
    assert parse("Electrical Solutions segment net sales increased 11% to $612 million. "
                 "Organic sales increased 9% in the quarter") == []


def test_a_snapshot_heading_naming_both_periods_does_not_hide_the_bullet_scope():
    # Bio-Techne 0001437749-17-013974
    got = _one("Fourth Quarter and Full Year FY2017 Snapshot ● Fourth quarter organic revenue increased by 8% (16% reported) to $156.6 million.")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 8.0)


def test_footnote_letters_and_a_period_phrase_may_sit_before_the_figure():
    # APi 0001628280-25-036849; GE 0000040545-23-000017; Honeywell-style 0000885590-19-000023
    assert _one("Organic net revenue growth (a) 8.3 % GAAP Gross Profit")["value_pct"] == 8.3
    assert _one("Organic revenue growth* for the quarter was approximately 12% year over year")["value_pct"] == 12.0
    assert _one("Organic Revenue Growth 1,2 of 3% Compared to Second Quarter of 2018")["value_pct"] == 3.0


def test_total_and_organic_growth_of_one_figure_is_not_read():
    # 0001564590-22-006025: "total and organic growth of 9% and 7%" -- the 9% is the total.
    assert parse("representing total and organic growth of 9% and 7% over the first half of 2021, respectively") == []


# Fix round 1.
def test_a_decline_in_organic_sales_is_negative():
    # Pool 0000950170-23-057113
    assert _one("a 21.3% decrease driven by a decline in core organic net sales of 13.5%, commodity deflation")["value_pct"] == -13.5
    assert _one("driven by a decline in organic sales of 4%, with lower volume")["value_pct"] == -4.0
    assert _one("reflecting a decrease in organic revenue of 3% for the quarter")["value_pct"] == -3.0
    assert _one("Organic revenue was negative 2% for the quarter")["value_pct"] == -2.0
    assert _one("a drop in organic sales of 5% year over year")["value_pct"] == -5.0


def _release(name):
    return open("/Users/enrico/claude-projects/equifolio/equifolio-data/data/bronze/release_text/" + name + ".txt",
                errors="ignore").read()


def test_a_parenthetical_reference_may_sit_in_the_gap():
    # STERIS 0001757898-20-000008: the total is 8%, the segment 11%.
    got = _one("Constant currency organic revenue (see Non-GAAP Financial Measures) growth was 8% for the fourth quarter of fiscal 2020.")
    assert got["value_pct"] == 8.0
    values = [g["value_pct"] for g in parse(STERIS)]
    assert values[:1] == [8.0] and 11.0 not in values


STERIS = (
    "Revenue increased 7% to $823.0 million compared with $768.2 million in the fourth quarter of fiscal 2019, "
    "with growth across all segments. Constant currency organic revenue (see Non-GAAP Financial Measures) growth "
    "was 8% for the fourth quarter of fiscal 2020. “We are pleased to end fiscal year 2020 well. Segment results follow. "
    "Healthcare Specialty Services as reported revenue grew 10% in the quarter to $148.8 million compared with "
    "$135.5 million in the fourth quarter of fiscal 2019. Constant currency organic revenue growth was 11% . "
    "Healthcare Specialty Services operating income was $16.0 million.")


def test_a_figure_after_the_first_segment_mention_needs_a_company_marker():
    # Hain 0000950170-25-016681: North America is -9%, the company's total is not stated.
    hain = ("The Company operates under two reportable segments: North America and International. "
            "North America The fiscal second quarter organic net sales decrease was 9% year-over-year, driven by lower sales. "
            "International The fiscal second quarter organic net sales decline was 4% year-over-year.")
    assert parse(hain) == []
    # The same wording with a company marker is the company's.
    assert _one("The Company operates under two reportable segments: North America and International. "
                "Total company organic net sales decreased 6% in the quarter.")["value_pct"] == -6.0


def test_organic_growth_inside_a_named_part_s_growth_is_not_the_company_s():
    # Parsons 0001564590-20-021525
    assert parse("Financial Highlights: • Revenue increases 7% year-over-year to $971 million • Strong revenue growth "
                 "driven by Federal Solutions growth of 13%, including organic growth of 11% • Net income increases 33%") == []
    # A total's own growth with an organic part is still the company's.
    assert _one("Total revenue growth of 8%, including organic growth of 6% • Net income")["value_pct"] == 6.0


def test_the_real_releases_do_not_serve_a_segment_figure():
    steris = parse(_release("0001757898-20-000008"))
    assert [g["value_pct"] for g in steris if g["scope"] == "quarterly"][:1] == [8.0]
    assert not any(g["value_pct"] in (11.0, 3.0, 15.0) for g in steris)
    assert parse(_release("0000950170-25-016681")) == []
    assert not any(g["value_pct"] == 11.0 for g in parse(_release("0001564590-20-021525")))


def test_the_quote_always_holds_the_figure():
    # Aon 0001628280-19-000769: a long sentence before the figure must not cut it from the quote.
    text = ("Our results for the quarter " + "reflect strong operational and financial performance across the firm " * 12
            + "highlighted by organic revenue growth of 6%, with growth across every solution line")
    got = _one(text)
    assert "organic revenue growth of 6%" in got["words"] and len(got["words"]) <= 400
    real = _one(_release("0001628280-19-000769"))
    assert "6%" in real["words"]


def test_fix_round_one_corpus_followups():
    # Caleres 0000014707-26-000080; Illumina 0001110803-26-000087; Sysco 0001193125-18-156749;
    # an E&P 0001104659-18-026638; Broadridge 0001383312-17-000048; Pro Forma table 0000082811-23-000150
    assert parse("Reported first quarter net sales of $667 million, up 8.5%. o Brand Portfolio sales increased 20.6%, "
                 "with organic sales up 5.8%.") == []
    assert _one("Second quarter sales increased 10%, with organic sales up 6%.")["value_pct"] == 6.0
    assert parse("up 4.8% from Q1 2025 (ROW 1 organic revenue growth of 3.5%)") == []
    assert parse("Total case volume increased 0.8% in the third quarter, with underlying organic growth of 0.1%.") == []
    assert parse("net daily natural gas equivalent production averaged 2,376 MMcfe/d, representing an organic growth rate of 11% versus the prior year period") == []
    assert parse("Recurring fee revenues rose 24% to $806 million. The increase in recurring fee revenues "
                 "reflected organic growth of 8%, including 4% from internal growth") == []
    assert parse("Six Months Ended Jun 30, 2023 Pro Forma Organic Sales Growth 1.5 % (b) (19.1) % 7.8 %") == []


def test_a_unit_s_margin_sentence_is_not_the_company_s_growth():
    # Avery Dennison 0001104659-18-046627
    assert parse("Retail Branding and Information Solutions expanded its margin significantly on organic growth "
                 "of nearly 10 percent, driven by strength in both RFID and the base business") == []


def test_a_two_column_table_under_quarter_and_year_headings_is_the_quarter():
    # IDEX 0000832101-24-000004: "(6 %) (1 %)" under "For the Quarter Ended ... For the Year Ended".
    got = _one("Consolidated Results For the Quarter Ended December 31, For the Year Ended December 31, "
               "(Dollars in millions) 2023 2022 Increase (Decrease) 2023 2022 Increase (Decrease) "
               "Net sales $ 788.9 $ 810.7 $ (21.8) Organic net sales growth* (6 %) (1 %) Gross profit")
    assert (got["scope"], got["value_pct"]) == ("quarterly", -6.0)


def test_idexx_part_and_4q_quarter_tokens():
    # IDEXX 0001144204-18-005002; 0000093556-19-000002 ("4Q'18")
    assert parse("supported by CAG Diagnostics recurring organic revenue growth of 13%, with") == []
    got = _one("4Q’18 Revenues Totaled $3.6 Billion, Up 5% Versus Prior Year, Including Robust Organic Growth Of 6%")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 6.0)


# Fix round 2: a prose gloss in parentheses is not a second table column.
def test_a_parenthetical_gloss_does_not_make_a_row_of_columns():
    # LKQ 0001065696-24-000005
    q = _one("For the fourth quarter of 2023, parts and services organic revenue increased 2.8% (3.4% on a per day basis), "
             "foreign exchange rates increased revenue by 2.7%")
    assert (q["scope"], q["value_pct"]) == ("quarterly", 2.8)
    y = _one("For the full year of 2023, parts and services organic revenue increased 4.7% (5.1% on a per day basis), "
             "foreign exchange rates increased revenue by 0.9%")
    assert (y["scope"], y["value_pct"]) == ("annual", 4.7)
    both = parse("For the full year, organic sales grew 4%. In the fourth quarter, organic sales grew 6% (8% excluding Russia).")
    assert [(g["scope"], g["value_pct"]) for g in both] == [("annual", 4.0), ("quarterly", 6.0)]


def test_the_lkq_releases_keep_their_quarter_and_year():
    a = {(g["scope"], g["value_pct"]) for g in parse(_release("0001065696-24-000005"))}
    assert ("quarterly", 2.8) in a and ("annual", 4.7) in a
    b = {(g["scope"], g["value_pct"]) for g in parse(_release("0001065696-25-000012"))}
    assert ("quarterly", -3.6) in b


def test_a_plain_two_column_row_under_quarter_and_year_headings_is_the_quarter_moodys_shape():
    # 0000724004-26-000039: "Three Months Ended ... Year Ended ... Organic revenues growth (non-GAAP) 2.6 % 3.4 %"
    got = _one("Three Months Ended March 31, 2025 Year Ended March 31, 2025 Total revenues growth 2.6 % 3.4 % "
               "Impact of acquisitions -- % -- % Organic revenues growth (non-GAAP) 2.6 % 3.4 % Currency translation (3.2 )% (2.2 )%")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 2.6)


def test_ingest_filings_writes_silver_from_the_cached_release(tmp_path):
    import pytest
    pl = pytest.importorskip("polars")
    from src.ingest import organic_growth

    cache = tmp_path / "bronze" / "release_text"
    cache.mkdir(parents=True)
    (cache / "0001783180-26-000030.txt").write_text(
        "Carrier's second-quarter sales of $6.4 billion increased 4% compared to the prior year. "
        "Organic sales increased 3% and foreign currency translation was a tailwind of 1%.")
    ends = {"CARR": {"quarterly": [date(2026, 3, 31)], "annual": [date(2025, 12, 31)]}}
    n = organic_growth.ingest_filings(
        [{"symbol": "CARR", "cik": 1783180, "accession": "0001783180-26-000030", "filed": "2026-07-29"}],
        as_of="2026-10-17", data_dir=str(tmp_path), ends=ends)
    assert n == 1
    df = pl.read_parquet(tmp_path / "silver" / "organic_growth_stated" / "dt=2026-10-17" / "data.parquet")
    row = df.row(0, named=True)
    assert (row["symbol"], row["period_end"], row["period_type"], row["value_pct"]) == \
        ("CARR", "2026-06-30", "quarterly", 3.0)
    assert row["url"] == ("https://www.sec.gov/Archives/edgar/data/1783180/"
                          "000178318026000030/0001783180-26-000030-index.htm")


def test_the_dataset_and_jobs_are_registered():
    from src.load.clickhouse import DATASET_TABLE
    from src.scheduler import JOBS
    assert DATASET_TABLE["organic_growth_stated"] == "organic_growth_stated"
    assert "ingest:organic-growth" in JOBS and "ingest:organic-growth-all" in JOBS


def test_a_release_is_one_row_per_period_type_whatever_end_it_is_dated_to():
    # The end is derived from the latest filed period end, so a re-run after the
    # 10-Q lands dates the same release differently; the key must not include it.
    import re
    from pathlib import Path
    ddl = Path("src/db/clickhouse/ddl/039_organic_growth_stated.sql").read_text()
    key = re.search(r"ORDER BY\s*\(([^)]*)\)", ddl).group(1)
    assert [c.strip() for c in key.split(",")] == ["symbol", "period_type", "accession"]


# Final review: an outlook is never a result; a quarter of a fiscal year is a quarter.
def test_a_bullet_hanging_from_a_guidance_lead_in_is_an_outlook():
    # Conagra 0000023217-25-000011: the fiscal 2025 guidance bullet was served as the quarter's -2%.
    text = ("● Reported diluted earnings per share (EPS) was $0.30, a 53.1% decrease. Adjusted EPS was $0.51, a 26.1% decrease. "
            "● The company’s fiscal 2025 guidance remains unchanged, reflecting: ● Organic net sales of approximately (2)% "
            "compared to fiscal 2024 ● Adjusted operating margin of approximately 13.4%")
    assert parse(text) == []
    assert parse("Outlook for fiscal 2026, as updated today: • Organic sales growth of 3% • Adjusted EPS of $4.10") == []
    got = parse(_release("0000023217-25-000011"))
    assert (-2.0) not in [g["value_pct"] for g in got]
    assert [(g["scope"], g["value_pct"]) for g in got][:1] == [("quarterly", -5.2)]


def test_prose_outlooks_are_not_results():
    filed = date(2026, 2, 10)
    assert parse("Looking ahead, we now see organic growth of approximately 4%.", filed=filed) == []
    assert parse("We will deliver organic revenue growth of 5% in 2026.", filed=filed) == []
    assert parse("Fiscal 2027 organic revenue growth of 4% and adjusted EPS of $3.00.", filed=filed) == []
    assert parse("The company plans organic growth of 3% next year.", filed=filed) == []
    assert parse("Our long-term framework calls for organic revenue growth of 5% annually.", filed=filed) == []


def test_a_later_fiscal_year_named_with_its_quarter_is_still_a_result():
    # A June fiscal-year company reports Q1 fiscal 2027 in October 2026.
    got = parse("First quarter fiscal 2027 organic sales increased 2%.", filed=date(2026, 10, 20))
    assert [(g["scope"], g["value_pct"]) for g in got] == [("quarterly", 2.0)]
    # A figure compared with a parenthetical "see" reference is not an outlook.
    assert _one("Organic revenue (see Non-GAAP Financial Measures) growth was 8% for the quarter.")["value_pct"] == 8.0


def test_a_quarter_of_the_fiscal_year_is_a_quarter():
    # Clorox 0000021076-25-000035 (Q4 FY25): "fourth quarter of fiscal year 2024" before the bullet.
    got = _one("All comparisons are with the fourth quarter of fiscal year 2024 unless otherwise stated. "
               "• Net sales increased 4% to $2.0 billion. Organic sales 1 increased 8%.")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 8.0)
    clx = [(g["scope"], g["value_pct"]) for g in parse(_release("0000021076-25-000035"))]
    assert clx[:1] == [("quarterly", 8.0)]
    # Conagra 0000023217-25-000011: "the third quarter of fiscal year 2025" scopes the headline bullet.
    assert [(g["scope"], g["value_pct"]) for g in parse(_release("0000023217-25-000011"))][:1] == [("quarterly", -5.2)]


def test_a_fourth_quarter_release_scopes_its_quarter_and_its_year():
    # Conagra 0000023217-25-000039: "● Fourth quarter: ... ● Full year fiscal 2025: ..."
    got = {(g["scope"], g["value_pct"]) for g in parse(_release("0000023217-25-000039"))}
    assert ("quarterly", -3.5) in got and ("annual", -2.9) in got
    first = {}
    for g in parse(_release("0000023217-25-000039")):
        first.setdefault(g["scope"], g["value_pct"])
    assert first == {"quarterly": -3.5, "annual": -2.9}


def test_outlook_rules_found_by_the_corpus_check_keep_real_results():
    # Stryker 0000310764-25-000005: "(NYSE:SYK)" after "2025 OUTLOOK" is not a lead-in colon.
    syk = parse(_release("0000310764-25-000005"))
    assert syk[0]["words"] == "Organic net sales increased 10.2%"
    # Church & Dwight 0000950170-25-011420: a results heading after "2025 OUTLOOK:" owns the bullets.
    assert parse(_release("0000950170-25-011420"))[0]["value_pct"] == 4.2
    # Campbell's 0000016732-25-000063: "planned" price realization is a result's cause, not a plan.
    assert _one("Organic net sales increased 1% to $2.3 billion primarily driven by 2% favorable volume/mix, "
                "partially offset by planned unfavorable net price realization")["value_pct"] == 1.0
    # Azenta 0001437749-25-002824: a CEO's "we see" a page below the table row does not refuse it.
    az = parse(_release("0001437749-25-002824"))
    assert (az[0]["scope"], az[0]["value_pct"]) == ("quarterly", 4.0)
    # 0001628280-25-049219: "Fiscal 2026 First Quarter" filed in 2025 is the quarter just reported.
    got = parse("Fiscal 2026 First Quarter Financial Highlights Sales of $498 million increased 3 percent, "
                "reflecting organic sales growth of 3 percent and a favorable currency effect of 1 percent",
                filed=date(2025, 11, 5))
    assert [g["value_pct"] for g in got] == [3.0]
    # Estee Lauder 0001001250-26-000017: "its fiscal 2026 full-year outlook now assumes:" heads the bullet.
    assert 3.0 not in [g["value_pct"] for g in parse(_release("0001001250-26-000017")) if g["scope"] == "annual"]


def test_a_total_column_after_two_businesses_is_not_the_first_column():
    # Global Payments 0001193125-26-342425: 4% is Consumer Payments, the total is 6%.
    assert parse("Consumer Payments Business Payments Total Total Revenue growth 33 % 32 % 33 % "
                 "Organic revenue growth (m) 4 % 32 % 6 % Less: Growth from contributions") == []


def test_hand_check_of_the_2025_26_corpus():
    # 0001193125-25-245901: "compared to our last fiscal year" is the year.
    assert _one("Fourth quarter revenue rose 9%. Fiscal 2025 has been a dynamic year of growth for our company, "
                "growing organic revenue by 8.4 percent compared to our last fiscal year")["scope"] == "annual"
    # Dycom 0000067215-26-000004: "compared to the prior year quarter" is the quarter.
    assert _one("Excluding acquired revenues and the extra week in our 53-week fiscal year, organic revenues increased "
                "16.6% compared to the prior year quarter, as our customers continued")["scope"] == "quarterly"
    # Tennant 0000097134-25-000024: a "full-year guidance" mention does not make the quarter's figure annual.
    assert _one("Tennant delivered solid second quarter results that keep us on track to achieve our full-year guidance,\" "
                "said the CEO. \"The organic sales decline of 4.5% is driven by the lapping of")["scope"] == "quarterly"
    # EVI 0001174947-25-001195: a three-year CAGR is not a period's growth.
    assert parse("§ The three-year compounded annual growth rate (CAGR) in organic revenue was 7%. Fourth Quarter") == []
    # Veracyte 0001193125-26-010114: a product line's revenue sentence.
    assert parse("Lung Diagnostics revenue excluding claims older than one year was $24.2 million, with core organic "
                 "growth of 41% over the prior year comparable period;") == []
    # Perrigo 0001585364-25-000054: "Organic 1 net sales" (a footnote mark) is the company's figure, read first.
    assert _one("• Organic 1 net sales decreased 0.4% as higher net sales in the Nutrition category were more than offset. "
                "• Excluding previously disclosed net lost distribution, organic net sales grew 1.8%.")["value_pct"] == -0.4
    # 0001833197-26-000033: a six-month figure is neither the quarter nor the year.
    assert parse("Second quarter net sales rose 9%. Six Months 2026 Results Compared to the Prior-Year Period Net sales "
                 "increased 10.8% to $314.8 million, primarily due to organic growth of 7.5% with the acquisition") == []
    # Under "Three Months Ended ... Six Months Ended" headings, a two-column row's first column is the quarter.
    got = _one("Three Months Ended June 30, Six Months Ended June 30, 2026 2025 2026 2025 Organic sales growth 3 % 4 % Other")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 3.0)


def test_hand_check_second_pass():
    # PepsiCo 0000077476-26-000037: "Second-Quarter and Year-to-Date Results ... 2.4% and 2.5%, respectively".
    got = _one("PepsiCo Reports Second-Quarter 2026 Results Second-Quarter and Year-to-Date Results 1 "
               "• Net revenue increased 6.4% and 7.3%, respectively • Organic revenue 2 increased 2.4% and 2.5%, respectively •")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 2.4)
    # Simply Good Foods 0001702744-25-000018: a "Year-to-Date Second Quarter" paragraph is not the quarter.
    assert parse("Year-to-Date Second Quarter 2025 Highlights vs. Year-to-Date Second Quarter 2024 • Net sales were $700.9 million "
                 "Net sales increased $80.0 million, or 12.9%, to $700.9 million. OWYN contributed $66.1 million, or 10.6%, "
                 "to reported net sales growth, while organic net sales grew 2.3%, driven by Quest.") == []
    # 0000703604-25-000071: acquisitions "closed in the second half of 2024" do not make a half-year figure.
    got = _one("Revenue increased $49.9 million, or 10.7%, to $518.0 million, driven by $23.3 million of incremental "
               "revenue from three acquisitions closed in the second half of 2024. Organic sales grew 6.0% over a year ago")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 6.0)
    # "three and six months ended": the first column is the quarter.
    got = _one("Reconciliation for the three and six months ended June 30, 2026 Total revenue change 1 % (6) % "
               "Organic revenue change (non-GAAP) 2 % (4) % ____")
    assert (got["scope"], got["value_pct"]) == ("quarterly", 2.0)
    # "in both the quarter and year to date" names the quarter right after the figure.
    assert _one("Organic revenue growth of 8% in both the quarter and year to date")["scope"] == "quarterly"
    # A. O. Smith 0000091142-26-000096: "North America Rest of World Total": 3% is North America.
    assert parse("Three Months Ended June 30, 2026 North America Rest of World Total Sales Growth (Decline) 5 % (19) % (1) % "
                 "Organic Sales Growth (Decline) (non-GAAP) 3 % (22) % (3) % Six Months Ended") == []

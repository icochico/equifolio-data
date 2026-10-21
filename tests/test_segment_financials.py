"""A new listing's reportable segments, and who each competes with."""
from __future__ import annotations

from datetime import date

from src.transform.segment_financials import assign, label, segment_facts, segment_text, summary

INSTANCE = """<?xml version="1.0"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
      xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:spcx="http://spacex.com/2026">
  <context id="c1"><entity><segment>
      <xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">spcx:ConnectivityMember</xbrldi:explicitMember>
      <xbrldi:explicitMember dimension="srt:ConsolidationItemsAxis">us-gaap:OperatingSegmentsMember</xbrldi:explicitMember>
    </segment></entity><period><startDate>2026-04-01</startDate><endDate>2026-06-30</endDate></period></context>
  <context id="c2"><entity><segment>
      <xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">spcx:AIMember</xbrldi:explicitMember>
    </segment></entity><period><startDate>2026-01-01</startDate><endDate>2026-06-30</endDate></period></context>
  <context id="c3"><entity><segment>
      <xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">spcx:ConnectivityMember</xbrldi:explicitMember>
      <xbrldi:explicitMember dimension="srt:ProductOrServiceAxis">spcx:ConsumerMember</xbrldi:explicitMember>
    </segment></entity><period><startDate>2026-04-01</startDate><endDate>2026-06-30</endDate></period></context>
  <context id="c4"><entity><segment>
      <xbrldi:explicitMember dimension="us-gaap:StatementBusinessSegmentsAxis">spcx:AIMember</xbrldi:explicitMember>
    </segment></entity><period><instant>2026-06-30</instant></period></context>
  <us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax contextRef="c1">4291000000</us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>
  <us-gaap:OperatingIncomeLoss contextRef="c1">1656000000</us-gaap:OperatingIncomeLoss>
  <us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax contextRef="c2">3379000000</us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>
  <us-gaap:SegmentExpenditureAdditionToLongLivedAssets contextRef="c2">-23551000000</us-gaap:SegmentExpenditureAdditionToLongLivedAssets>
  <us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax contextRef="c3">2485000000</us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax>
  <us-gaap:Goodwill contextRef="c4">11130000000</us-gaap:Goodwill>
</xbrl>"""


def test_segment_figures_are_read_from_the_segment_axis_alone():
    got = {(r["segment"], r["field"], r["months"]): r["value"] for r in segment_facts(INSTANCE)}
    assert got == {("Connectivity", "revenue", 3): 4291e6, ("Connectivity", "operating_income", 3): 1656e6,
                   ("AI", "revenue", 6): 3379e6, ("AI", "capex", 6): 23551e6}


def test_a_member_name_reads_as_its_label():
    assert label("spcx:ConnectivityMember") == "Connectivity"
    assert label("x:AISolutionsAndInfrastructureMember") == "AI Solutions And Infrastructure"
    assert label("abc:NorthAmericaSegmentMember") == "North America"


def test_a_segment_is_described_by_the_sentences_about_it_alone():
    text = ("In our Space segment, we launch reusable rockets. In our Connectivity segment, we operate "
            "Starlink satellites. Space revenue drives expansion across our Connectivity and AI segments. "
            "Our AI segment includes Grok and X. Our AI segment generated revenue of $818 million. "
            "Competition in our Space segment could adversely affect us.")
    got = segment_text(text, ["Space", "Connectivity", "AI"])
    assert got == {"Space": "In our Space segment, we launch reusable rockets.",
                   "Connectivity": "In our Connectivity segment, we operate Starlink satellites.",
                   "AI": "Our AI segment includes Grok and X."}


def test_each_peer_goes_to_the_segment_it_most_resembles():
    seg = {"Space": {"rocket": 0.8, "launch": 0.6}, "Connectivity": {"satellite": 0.7, "broadband": 0.7}}
    cands = {"RKLB": {"rocket": 0.9, "launch": 0.4}, "IRDM": {"satellite": 0.9, "broadband": 0.3},
             "BOTH": {"rocket": 0.5, "satellite": 0.57}, "LMT": {"rocket": 0.01, "satellite": 0.02},
             "FAINT": {"rocket": 0.02, "cookies": 0.99}, "NONE": {"cookies": 1.0}}
    got = assign(seg, cands, named={"LMT"})
    assert [p for p, _ in got["Space"]] == ["RKLB"]
    # LMT is named, so a faint likeness places it; FAINT, unnamed, is as faint
    # and is not placed; BOTH is too even to place; NONE is like neither.
    assert [p for p, _ in got["Connectivity"]] == ["IRDM", "LMT"]


def test_one_segment_is_no_sum_of_parts():
    assert assign({"Only": {"x": 1.0}}, {"P": {"x": 1.0}}) == {"Only": []}
    assert summary([("Only", "revenue", date(2026, 6, 30), 6, 10.0, date(2026, 8, 4))]) == []


def test_shares_growth_and_margins_come_from_the_latest_complete_period():
    j26, j25, f = date(2026, 6, 30), date(2025, 6, 30), date(2026, 8, 4)
    rows = [("Space", "revenue", j26, 6, 1581.0, f), ("Connectivity", "revenue", j26, 6, 7548.0, f),
            ("AI", "revenue", j26, 6, 3379.0, f), ("AI", "revenue", j26, 3, 2561.0, f),
            ("Space", "revenue", j25, 6, 1611.0, f), ("Connectivity", "revenue", j25, 6, 5062.0, f),
            ("AI", "revenue", j25, 6, 1465.0, f),
            ("Connectivity", "operating_income", j26, 6, 2844.0, f)]
    got = {x["segment"]: x for x in summary(rows)}
    assert got["Connectivity"]["months"] == 6
    assert round(got["Connectivity"]["revenue_share"], 3) == round(7548 / 12508, 3)
    assert round(got["AI"]["revenue_growth"], 3) == round(3379 / 1465 - 1, 3)
    assert round(got["Connectivity"]["operating_margin"], 3) == round(2844 / 7548, 3)
    assert got["Space"]["operating_margin"] is None
    # Before the 10-Q was filed there was nothing to read.
    assert summary(rows, as_of=date(2026, 8, 1)) == []


def test_the_reports_read_are_the_first_years_after_the_ipo():
    from src.transform.segment_financials import reports_in_window
    sub = {"filings": {"recent": {"form": ["10-Q", "8-K", "10-K"], "filingDate": ["2027-08-01", "2026-09-01", "2027-03-01"],
                                  "accessionNumber": ["late", "x", "k1"], "primaryDocument": ["", "", ""]}}}
    older = [{"form": ["10-Q", "10-Q"], "filingDate": ["2026-08-04", "2026-05-01"],
              "accessionNumber": ["q2", "before"], "primaryDocument": ["", ""]}]
    got = [r["accession"] for r in reports_in_window(sub, older, date(2026, 6, 12))]
    assert got == ["q2", "k1"]

"""Facts read from a filing's own XBRL instance, merged into companyfacts."""
from __future__ import annotations

from src.ingest.filing_xbrl import accessions_in, merge_into, parse_instance

INSTANCE = b"""<?xml version="1.0"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:ifrs-full="https://xbrl.ifrs.org/taxonomy/2025-03-27/ifrs-full"
  xmlns:dei="http://xbrl.sec.gov/dei/2025" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
  xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:tsm="http://www.tsmc.com/20251231"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <xbrli:context id="fy"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
  <xbrli:context id="seg"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier>
    <xbrli:segment><xbrldi:explicitMember dimension="x:A">x:B</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
    <xbrli:period><xbrli:startDate>2025-01-01</xbrli:startDate><xbrli:endDate>2025-12-31</xbrli:endDate></xbrli:period></xbrli:context>
  <xbrli:context id="end"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">1</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2025-12-31</xbrli:instant></xbrli:period></xbrli:context>
  <xbrli:unit id="twd"><xbrli:measure>iso4217:TWD</xbrli:measure></xbrli:unit>
  <xbrli:unit id="eps"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:TWD</xbrli:measure></xbrli:unitNumerator>
    <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
  <dei:DocumentType contextRef="fy">20-F</dei:DocumentType>
  <dei:DocumentFiscalYearFocus contextRef="fy">2025</dei:DocumentFiscalYearFocus>
  <dei:DocumentFiscalPeriodFocus contextRef="fy">FY</dei:DocumentFiscalPeriodFocus>
  <ifrs-full:Revenue contextRef="fy" unitRef="twd" decimals="-5">3809054000000</ifrs-full:Revenue>
  <ifrs-full:Revenue contextRef="seg" unitRef="twd" decimals="-5">999</ifrs-full:Revenue>
  <ifrs-full:BasicEarningsLossPerShare contextRef="fy" unitRef="eps" decimals="2">66.25</ifrs-full:BasicEarningsLossPerShare>
  <ifrs-full:Equity contextRef="end" unitRef="twd" xsi:nil="true"/>
  <tsm:CompanySpecificThing contextRef="fy" unitRef="twd">5</tsm:CompanySpecificThing>
</xbrli:xbrl>"""


def test_parse_reads_standard_taxonomies_and_skips_dimensions_nil_and_extensions():
    doc = parse_instance(INSTANCE, accession="0001-26-000001", filed="2026-04-16")
    ifrs = doc["facts"]["ifrs-full"]
    rev = ifrs["Revenue"]["units"]["TWD"]
    assert len(rev) == 1                                    # the segment context is dropped
    assert rev[0] == {"start": "2025-01-01", "end": "2025-12-31", "val": 3809054000000,
                      "accn": "0001-26-000001", "filed": "2026-04-16", "fy": 2025,
                      "fp": "FY", "form": "20-F"}
    assert ifrs["BasicEarningsLossPerShare"]["units"]["TWD/shares"][0]["val"] == 66.25
    assert "Equity" not in ifrs                              # xsi:nil
    assert "tsm" not in doc["facts"] and all("Company" not in k for k in ifrs)


def test_a_filing_known_only_by_its_cover_page_is_not_present():
    cf = {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2026-02-28", "val": 1, "accn": "0001-26-000001"}]}}}}}
    assert "0001-26-000001" not in accessions_in(cf)
    merge_into(cf, parse_instance(INSTANCE, accession="0001-26-000001", filed="2026-04-16"))
    assert "0001-26-000001" in accessions_in(cf)
    assert cf["facts"]["ifrs-full"]["Revenue"]["units"]["TWD"][0]["fy"] == 2025

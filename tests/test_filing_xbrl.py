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


def test_a_multi_class_cover_count_is_summed():
    """SpaceX states its shares per class and no total; companyfacts drops the
    per-class facts, which left it with no share count at all."""
    from src.ingest.filing_xbrl import parse_instance
    xml = """<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
      xmlns:dei="http://xbrl.sec.gov/dei/2024" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
      <xbrli:context id="A"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
        <xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassAMember</xbrldi:explicitMember></xbrli:segment>
        </xbrli:entity><xbrli:period><xbrli:instant>2026-07-28</xbrli:instant></xbrli:period></xbrli:context>
      <xbrli:context id="B"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
        <xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassBMember</xbrldi:explicitMember></xbrli:segment>
        </xbrli:entity><xbrli:period><xbrli:instant>2026-07-28</xbrli:instant></xbrli:period></xbrli:context>
      <xbrli:unit id="sh"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>
      <dei:DocumentType>10-Q</dei:DocumentType>
      <dei:EntityCommonStockSharesOutstanding contextRef="A" unitRef="sh" decimals="INF">7696293669</dei:EntityCommonStockSharesOutstanding>
      <dei:EntityCommonStockSharesOutstanding contextRef="B" unitRef="sh" decimals="INF">5485486276</dei:EntityCommonStockSharesOutstanding>
    </xbrli:xbrl>"""
    doc = parse_instance(xml, accession="0001628280-26-052535", filed="2026-08-04")
    pts = doc["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"]
    assert pts == [{"end": "2026-07-28", "val": 13181779945, "accn": "0001628280-26-052535",
                    "filed": "2026-08-04", "fy": None, "fp": None, "form": "10-Q"}]


def test_classes_counted_on_different_days_make_one_total():
    """IREN counts its Class A shares on 14 August and its 2 Class B shares on
    31 July. Summed per date that made two totals, and the 2 became IREN's
    share count; one cover is one total, dated at the latest class date."""
    from src.ingest.filing_xbrl import parse_instance
    xml = """<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
      xmlns:dei="http://xbrl.sec.gov/dei/2024" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
      <xbrli:context id="A"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
        <xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassAMember</xbrldi:explicitMember></xbrli:segment>
        </xbrli:entity><xbrli:period><xbrli:instant>2026-08-14</xbrli:instant></xbrli:period></xbrli:context>
      <xbrli:context id="B"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>
        <xbrli:segment><xbrldi:explicitMember dimension="us-gaap:StatementClassOfStockAxis">us-gaap:CommonClassBMember</xbrldi:explicitMember></xbrli:segment>
        </xbrli:entity><xbrli:period><xbrli:instant>2026-07-31</xbrli:instant></xbrli:period></xbrli:context>
      <xbrli:unit id="sh"><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unit>
      <dei:DocumentType>10-K</dei:DocumentType>
      <dei:EntityCommonStockSharesOutstanding contextRef="A" unitRef="sh" decimals="INF">394058648</dei:EntityCommonStockSharesOutstanding>
      <dei:EntityCommonStockSharesOutstanding contextRef="B" unitRef="sh" decimals="INF">2</dei:EntityCommonStockSharesOutstanding>
    </xbrli:xbrl>"""
    doc = parse_instance(xml, accession="0001878848-26-000052", filed="2026-08-27")
    pts = doc["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"]
    assert [(p["end"], p["val"]) for p in pts] == [("2026-08-14", 394058650)]


def _ctx(cid: str, instant: str, *members: tuple[str, str]) -> str:
    seg = "".join(f'<xbrldi:explicitMember dimension="{d}">{m}</xbrldi:explicitMember>'
                  for d, m in members)
    seg = f"<xbrli:segment>{seg}</xbrli:segment>" if seg else ""
    return (f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>'
            f'{seg}</xbrli:entity><xbrli:period><xbrli:instant>{instant}</xbrli:instant></xbrli:period>'
            f'</xbrli:context>')


_TYPE = "us-gaap:LongtermDebtTypeAxis"
_SENIOR = (_TYPE, "us-gaap:SeniorNotesMember")
_CONV = (_TYPE, "us-gaap:ConvertibleDebtMember")

# TeraWulf's 10-Q for September 2026 (0001628280-26-071671), in thousands of
# the filed dollars: its balance sheet states debt only per kind of debt.
WULF_Q3 = f"""<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:us-gaap="http://fasb.org/us-gaap/2026" xmlns:dei="http://xbrl.sec.gov/dei/2026"
  xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
  {_ctx("q", "2026-09-30")}{_ctx("y", "2025-12-31")}
  {_ctx("qs", "2026-09-30", _SENIOR)}{_ctx("qc", "2026-09-30", _CONV)}
  {_ctx("ys", "2025-12-31", _SENIOR)}{_ctx("yc", "2025-12-31", _CONV)}
  {_ctx("qn", "2026-09-30", ("us-gaap:DebtInstrumentAxis", "wulf:ConvertibleSeniorNotesDue2031Member"), _CONV)}
  <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <dei:DocumentType contextRef="q">10-Q</dei:DocumentType>
  <dei:DocumentFiscalYearFocus contextRef="q">2026</dei:DocumentFiscalYearFocus>
  <dei:DocumentFiscalPeriodFocus contextRef="q">Q3</dei:DocumentFiscalPeriodFocus>
  <us-gaap:Assets contextRef="q" unitRef="usd">8150702000</us-gaap:Assets>
  <us-gaap:Assets contextRef="y" unitRef="usd">6558182000</us-gaap:Assets>
  <us-gaap:LongTermDebtCurrent contextRef="qs" unitRef="usd">81330000</us-gaap:LongTermDebtCurrent>
  <us-gaap:LongTermDebtCurrent contextRef="qc" unitRef="usd">491544000</us-gaap:LongTermDebtCurrent>
  <us-gaap:LongTermDebtCurrent contextRef="ys" unitRef="usd">46316000</us-gaap:LongTermDebtCurrent>
  <us-gaap:LongTermDebtCurrent contextRef="yc" unitRef="usd">489767000</us-gaap:LongTermDebtCurrent>
  <us-gaap:LongTermDebtNoncurrent contextRef="qs" unitRef="usd">3032094000</us-gaap:LongTermDebtNoncurrent>
  <us-gaap:LongTermDebtNoncurrent contextRef="qc" unitRef="usd">1627342000</us-gaap:LongTermDebtNoncurrent>
  <us-gaap:LongTermDebtNoncurrent contextRef="ys" unitRef="usd">3052240000</us-gaap:LongTermDebtNoncurrent>
  <us-gaap:LongTermDebtNoncurrent contextRef="yc" unitRef="usd">1582788000</us-gaap:LongTermDebtNoncurrent>
  <us-gaap:LongTermDebtNoncurrent contextRef="qn" unitRef="usd">625260000</us-gaap:LongTermDebtNoncurrent>
  <us-gaap:LongTermDebt contextRef="qs" unitRef="usd">3113424000</us-gaap:LongTermDebt>
  <us-gaap:ConvertibleDebt contextRef="q" unitRef="usd">1627342000</us-gaap:ConvertibleDebt>
</xbrli:xbrl>"""


def test_debt_stated_only_per_kind_of_debt_is_summed():
    """From June 2026 TeraWulf tags its balance-sheet debt only per kind of
    debt (senior notes, convertibles); companyfacts drops dimensional facts,
    so $3.2B of senior notes vanished and total debt read $1.6B, not $5.2B."""
    from src.ingest.filing_xbrl import debt_by_type
    doc = debt_by_type(WULF_Q3, accession="0001628280-26-071671", filed="2026-11-06")
    got = {(tag, p["end"]): p for tag, body in doc["facts"]["us-gaap"].items()
           for p in body["units"]["USD"]}
    assert {k: p["val"] for k, p in got.items()} == {
        ("LongTermDebtCurrent", "2026-09-30"): 572874000,
        ("LongTermDebtCurrent", "2025-12-31"): 536083000,
        ("LongTermDebtNoncurrent", "2026-09-30"): 4659436000,
        ("LongTermDebtNoncurrent", "2025-12-31"): 4635028000,
    }
    p = got[("LongTermDebtNoncurrent", "2026-09-30")]
    assert (p["accn"], p["filed"], p["form"], p["fp"], p["by_type"]) == (
        "0001628280-26-071671", "2026-11-06", "10-Q", "Q3", True)


def test_a_per_type_breakdown_beside_a_stated_total_is_not_added():
    # The total is the line; one kind alone is not a breakdown to sum; and a
    # date with no balance sheet in the filing is a footnote's.
    from src.ingest.filing_xbrl import debt_by_type
    xml = f"""<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
      xmlns:us-gaap="http://fasb.org/us-gaap/2026" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
      {_ctx("q", "2026-09-30")}{_ctx("qs", "2026-09-30", _SENIOR)}{_ctx("qc", "2026-09-30", _CONV)}
      {_ctx("ms", "2026-05-07", _SENIOR)}{_ctx("mc", "2026-05-07", _CONV)}
      <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
      <us-gaap:Assets contextRef="q" unitRef="usd">900</us-gaap:Assets>
      <us-gaap:LongTermDebtNoncurrent contextRef="q" unitRef="usd">500</us-gaap:LongTermDebtNoncurrent>
      <us-gaap:LongTermDebtNoncurrent contextRef="qs" unitRef="usd">300
      </us-gaap:LongTermDebtNoncurrent>
      <us-gaap:LongTermDebtNoncurrent contextRef="qc" unitRef="usd">200</us-gaap:LongTermDebtNoncurrent>
      <us-gaap:LongTermDebtCurrent contextRef="qs" unitRef="usd">40</us-gaap:LongTermDebtCurrent>
      <us-gaap:LongTermDebtCurrent contextRef="ms" unitRef="usd">40</us-gaap:LongTermDebtCurrent>
      <us-gaap:LongTermDebtCurrent contextRef="mc" unitRef="usd">40</us-gaap:LongTermDebtCurrent>
    </xbrli:xbrl>"""
    assert debt_by_type(xml, accession="a", filed="2026-11-06")["facts"] == {}


def _wulf_cf_q2() -> dict:
    """companyfacts for TeraWulf's June 2026 10-Q (0001083301-26-000166): the
    only undimensioned debt fact is the current convertibles, $1,102.0M."""
    meta = {"accn": "0001083301-26-000166", "filed": "2026-08-05", "form": "10-Q", "fp": "Q2", "fy": 2026}
    k10 = {"accn": "0001083301-26-000031", "filed": "2026-02-27", "form": "10-K", "fp": "FY", "fy": 2025}
    return {"facts": {"us-gaap": {
        "Assets": {"units": {"USD": [{"end": "2026-06-30", "val": 7.4e9, **meta},
                                     {"end": "2025-12-31", "val": 6558182000, **k10}]}},
        "ConvertibleDebt": {"units": {"USD": [{"end": "2026-06-30", "val": 1101976000, **meta},
                                              {"end": "2025-12-31", "val": 1582788000, **k10}]}},
        "LongTermDebtNoncurrent": {"units": {"USD": [{"end": "2025-12-31", "val": 3052240000, **k10}]}},
    }}}


def test_only_a_filing_with_an_instrument_and_no_debt_line_is_read_for_its_kinds():
    from src.ingest.filing_xbrl import filings_stating_debt_by_type
    assert filings_stating_debt_by_type(_wulf_cf_q2(), since="2024-01-01") == [
        ("0001083301-26-000166", "2026-08-05")]
    assert filings_stating_debt_by_type(_wulf_cf_q2(), since="2026-09-01") == []


def test_per_kind_debt_is_read_once_and_kept(tmp_path):
    from src.ingest.filing_xbrl import add_debt_by_type
    calls = []

    def fetch(cik, accn, filed):
        calls.append(accn)
        return {"facts": {"us-gaap": {"LongTermDebtNoncurrent": {"units": {"USD": [
            {"end": "2026-06-30", "val": 4020400000, "accn": accn, "filed": filed, "by_type": True}]}}}}}
    for fresh in (1, 0):
        cf = _wulf_cf_q2()
        got = add_debt_by_type(cf, 1083301, tmp_path, fetch=fetch, since="2024-01-01")
        assert (got.points, got.fresh) == (1, fresh)
        pts = cf["facts"]["us-gaap"]["LongTermDebtNoncurrent"]["units"]["USD"]
        assert [p["val"] for p in pts] == [3052240000, 4020400000]
    assert calls == ["0001083301-26-000166"]          # the second run reads the cache


def test_a_filing_without_per_kind_debt_is_remembered_too(tmp_path):
    from src.ingest.filing_xbrl import add_debt_by_type
    calls = []

    def fetch(cik, accn, filed):
        calls.append(accn)
        return {"facts": {}}
    for _ in range(2):
        got = add_debt_by_type(_wulf_cf_q2(), 1083301, tmp_path, fetch=fetch, since="2024-01-01")
        assert got.points == 0
    assert len(calls) == 1


def test_a_per_kind_sum_beyond_the_liabilities_is_not_debt():
    """A subtotal member beside its parts (all notes, and each note) sums to
    twice the debt; nothing reconciled the sum. It cannot exceed what the
    company owes in all (its total liabilities, else its assets)."""
    from src.ingest.filing_xbrl import debt_by_type
    notes = (_TYPE, "us-gaap:NotesPayableOtherPayablesMember")
    xml = f"""<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance"
      xmlns:us-gaap="http://fasb.org/us-gaap/2026" xmlns:xbrldi="http://xbrl.org/2006/xbrldi">
      {_ctx("q", "2026-09-30")}{_ctx("qs", "2026-09-30", _SENIOR)}{_ctx("qc", "2026-09-30", _CONV)}
      {_ctx("qn", "2026-09-30", notes)}
      <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
      <us-gaap:Assets contextRef="q" unitRef="usd">900</us-gaap:Assets>
      <us-gaap:Liabilities contextRef="q" unitRef="usd">600</us-gaap:Liabilities>
      <us-gaap:LongTermDebtNoncurrent contextRef="qs" unitRef="usd">300
      </us-gaap:LongTermDebtNoncurrent>
      <us-gaap:LongTermDebtNoncurrent contextRef="qc" unitRef="usd">100
      </us-gaap:LongTermDebtNoncurrent>
      <us-gaap:LongTermDebtNoncurrent contextRef="qn" unitRef="usd">400
      </us-gaap:LongTermDebtNoncurrent>
      <us-gaap:LongTermDebtCurrent contextRef="qs" unitRef="usd">20</us-gaap:LongTermDebtCurrent>
      <us-gaap:LongTermDebtCurrent contextRef="qc" unitRef="usd">20</us-gaap:LongTermDebtCurrent>
    </xbrli:xbrl>"""
    assert debt_by_type(xml, accession="a", filed="2026-11-06")["facts"] == {}
    # Within what it owes, it stands.
    within = xml.replace(">600</us-gaap:Liabilities>", ">850</us-gaap:Liabilities>")
    got = debt_by_type(within, accession="a", filed="2026-11-06")["facts"]["us-gaap"]
    assert {t: b["units"]["USD"][0]["val"] for t, b in got.items()} == {
        "LongTermDebtNoncurrent": 800, "LongTermDebtCurrent": 40}

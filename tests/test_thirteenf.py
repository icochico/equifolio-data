"""13F holdings: info-table parse + row building with CUSIP->symbol resolution."""
from __future__ import annotations

from src.ingest.thirteenf import holdings_rows, parse_13f_infotable

INFOTABLE = """<?xml version="1.0"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
 <infoTable>
  <nameOfIssuer>APPLE INC</nameOfIssuer>
  <titleOfClass>COM</titleOfClass>
  <cusip>037833100</cusip>
  <value>1000000</value>
  <shrsOrPrnAmt><sshPrnamt>5000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
 </infoTable>
 <infoTable>
  <nameOfIssuer>UNMAPPED CO</nameOfIssuer>
  <titleOfClass>COM</titleOfClass>
  <cusip>999999999</cusip>
  <value>500000</value>
  <shrsOrPrnAmt><sshPrnamt>2000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
 </infoTable>
</informationTable>"""


def test_parse_infotable_extracts_holdings():
    rows = parse_13f_infotable(INFOTABLE)
    assert len(rows) == 2
    assert rows[0]["cusip"] == "037833100" and rows[0]["shares"] == 5000


def test_holdings_rows_shape_and_symbol_resolution():
    rows = holdings_rows(INFOTABLE, holder_cik="0001067983", holder_name="BERKSHIRE",
                         period_end="2025-03-31", filed="2025-05-15",
                         cusip_map={"037833100": "AAPL"})
    assert {r["symbol"] for r in rows} == {"AAPL", ""}   # unmapped cusip -> blank
    aapl = next(r for r in rows if r["cusip"] == "037833100")
    assert aapl == {
        "holder_cik": 1067983, "holder_name": "BERKSHIRE", "symbol": "AAPL",
        "cusip": "037833100", "issuer": "APPLE INC", "period_end": "2025-03-31",
        "shares": 5000.0, "value": 1000000.0, "filed": "2025-05-15",
    }

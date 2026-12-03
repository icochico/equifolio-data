"""Form 4 + 13F info-table parsers (fixtures; namespace + code handling)."""
from __future__ import annotations

from src.ingest.form4 import insider_rows, parse_form4
from src.ingest.thirteenf import parse_13f_infotable

FORM4 = """<ownershipDocument>
  <issuer><issuerTradingSymbol>AAPL</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerName>COOK TIMOTHY D</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle></reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2024-05-01</value></transactionDate>
      <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>1000</value></transactionShares>
        <transactionPricePerShare><value>180.5</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>"""

# 13F info table carries a default namespace -> parser must strip it.
INFOTABLE = """<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable>
    <nameOfIssuer>APPLE INC</nameOfIssuer><titleOfClass>COM</titleOfClass>
    <cusip>037833100</cusip><value>1000</value>
    <shrsOrPrnAmt><sshPrnamt>500</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
</informationTable>"""


def test_form4_parses_transaction():
    rows = parse_form4(FORM4)
    assert len(rows) == 1
    r = rows[0]
    assert r["symbol"] == "AAPL"
    assert r["insider_name"] == "COOK TIMOTHY D"
    assert r["insider_role"] == "CEO"
    assert r["code"] == "S"
    assert r["shares"] == 1000.0
    assert r["price"] == 180.5
    assert r["value"] == 180500.0
    assert r["acquired_disposed"] == "D"


def test_insider_rows_shape_matches_the_table():
    rows = insider_rows(FORM4, filed="2024-05-03")
    assert len(rows) == 1
    r = rows[0]
    assert "acquired_disposed" not in r        # dropped for the table
    assert r["filed"] == "2024-05-03"          # PIT stamp added
    assert set(r) == {"symbol", "insider_name", "insider_role", "txn_date",
                      "code", "shares", "price", "value", "filed", "ownership",
                      "accession"}


def test_13f_infotable_strips_namespace():
    rows = parse_13f_infotable(INFOTABLE)
    assert len(rows) == 1
    r = rows[0]
    assert r["issuer"] == "APPLE INC"
    assert r["cusip"] == "037833100"
    assert r["shares"] == 500.0
    assert r["value"] == 1000.0

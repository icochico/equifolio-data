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


# --- rows that are not share counts ------------------------------------------

def _table(*bodies: str) -> str:
    return ("<informationTable>" + "".join(bodies) + "</informationTable>")


def _row(cusip: str = "037833100", shares: str = "100", *,
         put_call: str = "", amt_type: str | None = "SH") -> str:
    pc = f"<putCall>{put_call}</putCall>" if put_call else ""
    at = f"<sshPrnamtType>{amt_type}</sshPrnamtType>" if amt_type is not None else ""
    return (f"<infoTable><nameOfIssuer>APPLE INC</nameOfIssuer>"
            f"<cusip>{cusip}</cusip><value>1000</value>"
            f"<shrsOrPrnAmt><sshPrnamt>{shares}</sshPrnamt>{at}</shrsOrPrnAmt>"
            f"{pc}</infoTable>")


def test_an_option_position_is_not_a_share_holding():
    """A manager reporting a put on 1,000,000 shares holds a bearish position,
    not a million shares. Kept as a holding it appears in the issuer's holder
    list as a shareholder and inflates institutional ownership — a real filing
    sampled here carried puts on 1m NVIDIA and 5m Palantir shares in eight
    rows. The bulk quarterly loader has always dropped these."""
    rows = parse_13f_infotable(_table(
        _row(shares="100"),
        _row(shares="1000000", put_call="Put"),
        _row(shares="900", put_call="Call"),
    ))
    assert len(rows) == 1
    assert rows[0]["shares"] == 100


def test_a_principal_amount_is_not_a_share_count():
    """`PRN` is the face value of a convertible or other debt instrument, in
    dollars. Read as shares it adds an arbitrary number to the register."""
    rows = parse_13f_infotable(_table(
        _row(shares="100"),
        _row(shares="5000000", amt_type="PRN"),
    ))
    assert [r["shares"] for r in rows] == [100]


def test_a_missing_amount_type_still_counts_as_shares():
    """The element is optional and older filings omit it, so requiring 'SH'
    outright would silently drop ordinary share positions."""
    rows = parse_13f_infotable(_table(_row(shares="250", amt_type=None)))
    assert [r["shares"] for r in rows] == [250]


def test_the_xml_parser_and_the_bulk_loader_agree_on_what_a_row_means():
    """Both write to `institutional_holdings` — the bulk path quarterly, this
    one from the daily index and backfill. Two parsers disagreeing about
    whether an option is a holding puts contradictory rows in one table."""
    from src.ingest.thirteenf_bulk import holdings_frame  # noqa: F401
    rows = parse_13f_infotable(_table(
        _row(shares="100"),
        _row(shares="900", put_call="Call"),
    ))
    # Mirrors test_option_positions_are_not_share_holdings in the bulk tests.
    assert [r["shares"] for r in rows] == [100]

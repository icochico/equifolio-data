"""N-PORT read from EDGAR for the funds whose portfolios are mostly private."""
from pathlib import Path

from src.ingest import nport_edgar

FIXTURE = Path(__file__).parent / "fixtures" / "nport" / "rvi_2026-06-30.xml"


def test_a_filing_reads_into_the_bulk_shape():
    """Robinhood Ventures Fund I's June 2026 N-PORT, as filed."""
    rows = nport_edgar.parse_filing(FIXTURE.read_bytes())
    by_title = {r["title"]: r for r in rows}
    assert {r["fund_series_id"] for r in rows} == {"CIK0002085091"}
    assert {r["period_end"] for r in rows} == {"2026-06-30"}
    assert {r["fund_name"] for r in rows} == {"Robinhood Ventures Fund I"}
    openai = by_title["OpenAI Group PBC (Class A Common Stock)"]
    assert openai["asset_cat"] == "EC" and openai["holding_cusip"].startswith("~")
    assert openai["fair_value_level"] == "3" and openai["restricted"] == 1
    assert round(openai["pct"], 2) == 11.0
    # Databricks' two series stay two positions.
    assert sum("Databricks" in t for t in by_title) == 2
    # The money-market fund is the fund's cash, tagged as such.
    cash = [r for r in rows if r["asset_cat"] == "STIV"]
    assert len(cash) == 1 and round(cash[0]["pct"], 1) == 32.3
    assert len(rows) == 15


def test_only_filings_valued_after_the_newest_on_file_are_read():
    subs = {"filings": {"recent": {
        "form": ["NPORT-P", "N-CSR", "NPORT-P", "NPORT-P/A"],
        "reportDate": ["2026-06-30", "2026-03-31", "2026-03-31", "2026-06-30"],
        "accessionNumber": ["A2", "C1", "A1", "A3"],
        "primaryDocument": ["xslFormNPORT-P_X01/primary_doc.xml"] * 4,
    }}}
    got = nport_edgar.newer_filings("2085091", "2026-03-31", fetch=lambda _cik: subs)
    # The original, then its amendment, which therefore wins; raw XML, not the XSL view.
    assert [f["accession"] for f in got] == ["A2", "A3"]
    assert {f["doc"] for f in got} == {"primary_doc.xml"}


def test_a_filings_net_assets_are_read():
    row = nport_edgar.parse_filing_totals(FIXTURE.read_bytes())
    assert row == {"fund_series_id": "CIK0002085091", "fund_name": "Robinhood Ventures Fund I",
                   "period_end": "2026-06-30", "net_assets": 681768890.13, "total_assets": 686489558.83}

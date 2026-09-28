"""SGML full-submission extractors + accession-driven ingest (fixtures/monkeypatch)."""
from __future__ import annotations

import pytest

from src.ingest import submission

# Minimal but real-shaped full-submission .txt for a Form 4.
FORM4_TXT = """<SEC-DOCUMENT>0000066740-26-000255.txt : 20260724
<SEC-HEADER>
CONFORMED PERIOD OF REPORT:	20260722
</SEC-HEADER>
<DOCUMENT>
<TYPE>4
<SEQUENCE>1
<FILENAME>form4.xml
<TEXT>
<XML>
<?xml version="1.0"?>
<ownershipDocument>
  <issuer><issuerCik>0000320193</issuerCik><issuerTradingSymbol>AAPL</issuerTradingSymbol></issuer>
  <reportingOwner><reportingOwnerId><rptOwnerName>COOK TIMOTHY D</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><officerTitle>CEO</officerTitle></reportingOwnerRelationship></reportingOwner>
  <nonDerivativeTable><nonDerivativeTransaction>
    <transactionDate><value>2026-07-22</value></transactionDate>
    <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
    <transactionAmounts>
      <transactionShares><value>1000</value></transactionShares>
      <transactionPricePerShare><value>200</value></transactionPricePerShare>
      <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
    </transactionAmounts>
  </nonDerivativeTransaction></nonDerivativeTable>
</ownershipDocument>
</XML>
</TEXT>
</DOCUMENT>
</SEC-DOCUMENT>"""

THIRTEENF_TXT = """<SEC-HEADER>
CONFORMED PERIOD OF REPORT:	20260630
</SEC-HEADER>
<DOCUMENT><TYPE>INFORMATION TABLE<TEXT>
<ns1:informationTable xmlns:ns1="http://www.sec.gov/edgar/document/thirteenf/informationtable">
 <ns1:infoTable><ns1:nameOfIssuer>APPLE INC</ns1:nameOfIssuer><ns1:cusip>037833100</ns1:cusip>
  <ns1:value>1000</ns1:value><ns1:shrsOrPrnAmt><ns1:sshPrnamt>500</ns1:sshPrnamt></ns1:shrsOrPrnAmt></ns1:infoTable>
</ns1:informationTable>
</TEXT></DOCUMENT>"""


def test_ownership_xml_extracted():
    xml = submission.ownership_xml(FORM4_TXT)
    assert xml.startswith("<ownershipDocument>") and xml.endswith("</ownershipDocument>")
    assert "AAPL" in xml


def test_infotable_xml_and_period():
    assert submission.period_of_report(THIRTEENF_TXT) == "2026-06-30"
    xml = submission.infotable_xml(THIRTEENF_TXT)
    assert xml.startswith("<ns1:informationTable") and xml.endswith("</ns1:informationTable>")


def test_primary_html_picks_matching_document():
    txt = ("<DOCUMENT><TYPE>SC 13D/A<TEXT><html>(13) PERCENT OF CLASS 5.6%</html></TEXT></DOCUMENT>"
           "<DOCUMENT><TYPE>EX-99<TEXT>exhibit noise</TEXT></DOCUMENT>")
    body = submission.primary_html(txt, "SC 13")
    assert "PERCENT OF CLASS" in body and "exhibit" not in body


def test_missing_returns_none():
    assert submission.ownership_xml("no xml here") is None
    assert submission.infotable_xml("nope") is None
    assert submission.period_of_report("nope") is None


def test_accession_driven_form4_ingest(tmp_path, monkeypatch):
    pytest.importorskip("polars")
    import polars as pl

    monkeypatch.setattr("src.ingest.sec.full_submission", lambda cik, acc: FORM4_TXT)
    from src.ingest.form4 import ingest_insider_filings

    n = ingest_insider_filings(
        [{"cik": "320193", "accession": "0000066740-26-000255", "filed": "2026-07-24"}],
        as_of="2026-07-24", data_dir=str(tmp_path))
    assert n == 1
    df = pl.read_parquet(str(tmp_path / "silver" / "insider_transactions" / "dt=2026-07-24" / "*.parquet"))
    r = df.row(0, named=True)
    assert r["symbol"] == "AAPL" and r["code"] == "S" and r["filed"] == "2026-07-24"
    # exactly one full-submission fetch, no submissions.json/index.json
    assert (tmp_path / "bronze" / "edgar" / "insider_transactions" / "dt=2026-07-24"
            / "0000320193__0000066740-26-000255.xml").exists()


def test_a_form4_that_could_not_be_read_is_not_reported_done(tmp_path, monkeypatch):
    """Only filings actually read may be marked seen. A failed fetch used to be
    skipped silently while the batch was marked seen, and was never retried."""
    pytest.importorskip("polars")

    def flaky(cik, acc):
        if acc == "bad":
            raise OSError("connection reset")
        return FORM4_TXT
    monkeypatch.setattr("src.ingest.sec.full_submission", flaky)
    from src.ingest.form4 import ingest_insider_filings

    done: list[dict] = []
    ingest_insider_filings(
        [{"cik": "320193", "accession": "bad", "filed": "2026-07-24"},
         {"cik": "320193", "accession": "0000066740-26-000255", "filed": "2026-07-24"}],
        as_of="2026-07-24", data_dir=str(tmp_path), done=done)
    assert [f["accession"] for f in done] == ["0000066740-26-000255"]


def test_a_form4_is_recorded_under_every_ticker_of_its_issuer():
    """Alphabet's Form 4s name GOOGL; GOOG is the same issuer and had none."""
    from src.ingest.form4 import insider_rows, issuer_cik
    from src.ingest.submission import ownership_xml
    xml = ownership_xml(FORM4_TXT)
    cik = issuer_cik(xml)
    assert cik
    rows = insider_rows(xml, "2026-07-24", aliases={cik: ["AAPL", "AAPL.X"]})
    assert sorted({r["symbol"] for r in rows}) == ["AAPL", "AAPL.X"]
    assert len(rows) == 2 * len(insider_rows(xml, "2026-07-24"))

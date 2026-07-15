"""Form 4 (insider transactions) scraper + pure XML parser.

Form 4 XML (`ownershipDocument`) carries the issuer, the reporting owner and role,
and non-derivative transactions with code/date/shares/price. `parse_form4` is pure
(stdlib ElementTree) and fixture-tested; the scraper locates filings via the
submissions index and writes bronze/silver.

CLI:  python -m src.ingest.form4 0000320193   # live sample from AAPL's Form 4s
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest import sec
from src.ingest.base import BaseScraper

if TYPE_CHECKING:
    import polars as pl


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _f(s: str | None) -> float | None:
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


def _role(rel: ET.Element | None) -> str:
    if rel is None:
        return ""
    title = (rel.findtext("officerTitle") or "").strip()
    if title:
        return title
    if (rel.findtext("isDirector") or "") in ("1", "true"):
        return "Director"
    if (rel.findtext("isTenPercentOwner") or "") in ("1", "true"):
        return "10% Owner"
    if (rel.findtext("isOfficer") or "") in ("1", "true"):
        return "Officer"
    return ""


def parse_form4(xml: str) -> list[dict]:
    root = _strip_ns(ET.fromstring(xml))
    symbol = (root.findtext("./issuer/issuerTradingSymbol") or "").strip().upper()
    owner = (root.findtext("./reportingOwner/reportingOwnerId/rptOwnerName") or "").strip()
    role = _role(root.find("./reportingOwner/reportingOwnerRelationship"))

    rows: list[dict] = []
    for t in root.findall("./nonDerivativeTable/nonDerivativeTransaction"):
        shares = _f(t.findtext("./transactionAmounts/transactionShares/value"))
        if shares is None:
            continue
        price = _f(t.findtext("./transactionAmounts/transactionPricePerShare/value"))
        rows.append({
            "symbol": symbol,
            "insider_name": owner,
            "insider_role": role,
            "txn_date": (t.findtext("./transactionDate/value") or "").strip(),
            "code": (t.findtext("./transactionCoding/transactionCode") or "").strip(),
            "shares": shares,
            "price": price,
            "value": (shares * price) if price is not None else None,
            "acquired_disposed": (
                t.findtext("./transactionAmounts/transactionAcquiredDisposedCode/value") or ""
            ).strip(),
        })
    return rows


class Form4Scraper(BaseScraper):
    source = "edgar"
    dataset = "insider_transactions"

    def __init__(self, cik: str, data_dir=None) -> None:
        super().__init__(data_dir)
        self.cik = str(cik).zfill(10)

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for f in sec.recent_filings(self.cik, "4", limit=20):
            # primaryDocument is the XSL-rendered HTML (xsl.../form4.xml); the raw
            # XML is the same filename at the filing root.
            doc = f["primary_doc"].rsplit("/", 1)[-1]
            xml = sec.get_text(sec.doc_url(self.cik, f["accession"], doc))
            (bdir / f"{f['accession']}.xml").write_text(xml)
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        rows: list[dict] = []
        for p in bronze_dir.glob("*.xml"):
            try:
                rows += parse_form4(p.read_text())
            except ET.ParseError:
                continue
        import polars as pl  # lazy

        return pl.DataFrame(rows)


if __name__ == "__main__":
    cik = (sys.argv[1] if len(sys.argv) > 1 else "0000320193").zfill(10)
    filings = sec.recent_filings(cik, "4", limit=1)
    if not filings:
        print("no Form 4 filings found")
        raise SystemExit
    f = filings[0]
    doc = f["primary_doc"].rsplit("/", 1)[-1]  # raw XML, not the xsl-rendered HTML
    xml = sec.get_text(sec.doc_url(cik, f["accession"], doc))
    for r in parse_form4(xml):
        print(f"  {r['txn_date']}  {r['code']}  {r['shares']:>12,.0f} @ {r['price']}"
              f"  {r['insider_name']} ({r['insider_role']})")

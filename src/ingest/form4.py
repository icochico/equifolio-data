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

from src.ingest import sec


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


def insider_rows(xml: str, filed: str) -> list[dict]:
    """Form 4 XML + filing date -> insider_transactions rows (pure). Drops the
    parser's acquired_disposed and stamps the PIT `filed` date."""
    out: list[dict] = []
    for r in parse_form4(xml):
        out.append({
            "symbol": r["symbol"], "insider_name": r["insider_name"],
            "insider_role": r["insider_role"], "txn_date": r["txn_date"],
            "code": r["code"], "shares": r["shares"], "price": r["price"],
            "value": r["value"], "filed": filed,
        })
    return out


_SCHEMA = {"symbol": "Utf8", "insider_name": "Utf8", "insider_role": "Utf8",
           "txn_date": "Utf8", "code": "Utf8", "shares": "Float64",
           "price": "Float64", "value": "Float64", "filed": "Utf8"}


def ingest_insider(ciks: list[str], as_of: str | None = None, data_dir=None,
                   limit: int = 20) -> int:
    """Fetch each issuer's recent Form 4 filings, write raw XML to bronze and a
    combined insider_transactions silver partition. Form 4 carries the ticker, so
    no CUSIP resolution is needed. Returns transaction-row count."""
    import os

    import polars as pl

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = root / "bronze" / "edgar" / "insider_transactions" / f"dt={as_of}"
    bronze.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    for cik in ciks:
        cik = str(cik).zfill(10)
        for f in sec.recent_filings(cik, "4", limit=limit):
            # primaryDocument is the XSL-rendered HTML; the raw XML is the basename.
            doc = f["primary_doc"].rsplit("/", 1)[-1]
            try:
                xml = sec.get_text(sec.doc_url(cik, f["accession"], doc))
                (bronze / f"{cik}__{f['accession']}.xml").write_text(xml)
                rows += insider_rows(xml, f["filing_date"])
            except (ET.ParseError, OSError):
                continue

    out = root / "silver" / "insider_transactions" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(out)
    return len(rows)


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

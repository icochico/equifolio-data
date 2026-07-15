"""13F-HR (institutional holdings) scraper + pure information-table parser.

The 13F information table XML lists one <infoTable> per holding (issuer, CUSIP,
value, shares). `parse_13f_infotable` is pure and namespace-tolerant; holder_cik
and period_end come from the filing metadata (passed by the scraper). CUSIP->
symbol resolution is a separate lookup (13F reports CUSIP, not ticker).

CLI:  python -m src.ingest.thirteenf 0001067983   # Berkshire Hathaway
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING

from src.ingest import sec
from src.ingest.base import BaseScraper
from src.ingest.form4 import _f, _strip_ns

if TYPE_CHECKING:
    import polars as pl


def parse_13f_infotable(xml: str) -> list[dict]:
    root = _strip_ns(ET.fromstring(xml))
    rows: list[dict] = []
    for it in root.findall("./infoTable"):
        cusip = (it.findtext("cusip") or "").strip()
        shares = _f(it.findtext("./shrsOrPrnAmt/sshPrnamt"))
        if not cusip or shares is None:
            continue
        rows.append({
            "issuer": (it.findtext("nameOfIssuer") or "").strip(),
            "cusip": cusip,
            "title_of_class": (it.findtext("titleOfClass") or "").strip(),
            "value": _f(it.findtext("value")),
            "shares": shares,
        })
    return rows


def _find_infotable_doc(cik: str, accession: str) -> str | None:
    """Pick the information-table XML from the filing's index JSON."""
    import json

    acc = accession.replace("-", "")
    idx = json.loads(
        sec._get(f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/index.json")
    )
    for item in idx.get("directory", {}).get("item", []):
        name = item.get("name", "")
        if name.endswith(".xml") and "infotable" in name.lower():
            return name
    # fallback: any xml that isn't the primary_doc header
    for item in idx.get("directory", {}).get("item", []):
        if item.get("name", "").endswith(".xml") and "primary_doc" not in item["name"]:
            return item["name"]
    return None


class ThirteenFHoldingsScraper(BaseScraper):
    source = "edgar"
    dataset = "institutional_holdings"

    def __init__(self, cik: str, data_dir=None) -> None:
        super().__init__(data_dir)
        self.cik = str(cik).zfill(10)

    def fetch(self, date: str) -> Path:
        bdir = self.bronze_dir(date)
        bdir.mkdir(parents=True, exist_ok=True)
        for f in sec.recent_filings(self.cik, "13F-HR", limit=4):
            doc = _find_infotable_doc(self.cik, f["accession"])
            if not doc:
                continue
            xml = sec.get_text(sec.doc_url(self.cik, f["accession"], doc))
            (bdir / f"{f['accession']}__{f['report_date']}.xml").write_text(xml)
        return bdir

    def parse(self, bronze_dir: Path) -> "pl.DataFrame":
        rows: list[dict] = []
        for p in bronze_dir.glob("*.xml"):
            period_end = p.stem.split("__")[-1]
            for r in parse_13f_infotable(p.read_text()):
                rows.append({"holder_cik": int(self.cik), "period_end": period_end, **r})
        import polars as pl  # lazy

        return pl.DataFrame(rows)


if __name__ == "__main__":
    cik = (sys.argv[1] if len(sys.argv) > 1 else "0001067983").zfill(10)
    filings = sec.recent_filings(cik, "13F-HR", limit=1)
    if not filings:
        print("no 13F-HR filings found")
        raise SystemExit
    f = filings[0]
    doc = _find_infotable_doc(cik, f["accession"])
    rows = parse_13f_infotable(sec.get_text(sec.doc_url(cik, f["accession"], doc)))
    tot = sum(r["value"] or 0 for r in rows)
    print(f"{len(rows)} holdings, report {f['report_date']}, total value {tot:,.0f}")
    for r in sorted(rows, key=lambda x: -(x["value"] or 0))[:8]:
        print(f"  {r['issuer'][:28]:28} {r['cusip']}  {r['shares']:>14,.0f}  {r['value']:>14,.0f}")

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

from src.ingest import sec
from src.ingest.form4 import _f, _strip_ns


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


def holdings_rows(xml: str, *, holder_cik: str, holder_name: str, period_end: str,
                  filed: str, cusip_map: dict[str, str]) -> list[dict]:
    """Info-table XML + filing metadata -> institutional_holdings rows. Pure.
    CUSIP is resolved to a ticker via cusip_map (blank when unmapped)."""
    out: list[dict] = []
    for r in parse_13f_infotable(xml):
        out.append({
            "holder_cik": int(holder_cik),
            "holder_name": holder_name,
            "symbol": cusip_map.get(r["cusip"], ""),
            "cusip": r["cusip"],
            "issuer": r["issuer"],
            "period_end": period_end,
            "shares": r["shares"],
            "value": r["value"],
            "filed": filed,
        })
    return out


_SCHEMA = {"holder_cik": "Int64", "holder_name": "Utf8", "symbol": "Utf8",
           "cusip": "Utf8", "issuer": "Utf8", "period_end": "Utf8",
           "shares": "Float64", "value": "Float64", "filed": "Utf8"}


def _write_silver(rows: list[dict], root: Path, as_of: str) -> int:
    import polars as pl

    out = root / "silver" / "institutional_holdings" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(out)
    return len(rows)


def _bronze_dir(root: Path, as_of: str) -> Path:
    bdir = root / "bronze" / "edgar" / "institutional_holdings" / f"dt={as_of}"
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def ingest_institutional(ciks: list[str], cusip_map: dict[str, str] | None = None,
                         as_of: str | None = None, data_dir=None, limit: int = 1) -> int:
    """Per-CIK path (fixed watchlist / seed fallback): fetch each manager's latest
    13F-HR. Prefer `ingest_institutional_filings` for market-wide runs."""
    import os

    cusip_map = cusip_map or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    rows: list[dict] = []
    for cik in ciks:
        cik = str(cik).zfill(10)
        name = sec.submissions(cik).get("name", "")
        for f in sec.recent_filings(cik, "13F-HR", limit=limit):
            doc = _find_infotable_doc(cik, f["accession"])
            if not doc:
                continue
            xml = sec.get_text(sec.doc_url(cik, f["accession"], doc))
            (bronze / f"{cik}__{f['accession']}.xml").write_text(xml)
            rows += holdings_rows(xml, holder_cik=cik, holder_name=name,
                                  period_end=f["report_date"], filed=f["filing_date"],
                                  cusip_map=cusip_map)
    return _write_silver(rows, root, as_of)


def ingest_institutional_filings(filings: list[dict], cusip_map: dict[str, str] | None = None,
                                 as_of: str | None = None, data_dir=None) -> int:
    """Accession-driven: fetch exactly the 13F-HR filings from the daily index — one
    full-submission request each (carries the info table AND the report period, so
    no submissions.json/index.json lookup). `filings` = [{cik, company, accession,
    filed}]. Returns holding-row count."""
    import os

    from src.ingest.submission import infotable_xml, period_of_report

    cusip_map = cusip_map or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    rows: list[dict] = []
    for f in filings:
        cik, acc = str(f["cik"]).zfill(10), f["accession"]
        try:
            sub = sec.full_submission(cik, acc)
        except OSError:
            continue
        xml = infotable_xml(sub)
        if not xml:
            continue
        (bronze / f"{cik}__{acc}.xml").write_text(xml)
        rows += holdings_rows(xml, holder_cik=cik, holder_name=f.get("company", ""),
                              period_end=period_of_report(sub) or "",
                              filed=f.get("filed", ""), cusip_map=cusip_map)
    return _write_silver(rows, root, as_of)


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

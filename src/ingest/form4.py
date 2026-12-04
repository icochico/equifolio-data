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
            # D (held directly) or I (through a spouse, trust or entity). Left
            # blank when the filing omits it: guessing D would claim a
            # direct holding the filer never stated.
            "ownership": (
                t.findtext("./ownershipNature/directOrIndirectOwnership/value") or ""
            ).strip().upper(),
        })
    return rows


def issuer_cik(xml: str) -> str:
    """The issuer's CIK as filed, unpadded ("" when absent)."""
    root = _strip_ns(ET.fromstring(xml))
    return (root.findtext("./issuer/issuerCik") or "").strip().lstrip("0")


def insider_rows(xml: str, filed: str,
                 aliases: dict[str, list[str]] | None = None,
                 accession: str = "") -> list[dict]:
    """Form 4 XML + filing date -> insider_transactions rows (pure). Drops the
    parser's acquired_disposed and stamps the PIT `filed` date and the accession.

    Ownership and accession are part of the table's key: a director who buys
    18,072 shares at $83 directly and another 18,072 at $83 through a spouse
    made two trades, and without them the second replaced the first.

    `aliases` maps an issuer CIK (unpadded) to every ticker it lists. A Form 4
    names one trading symbol, and Alphabet's name GOOGL: GOOG, the same company,
    showed no insider activity at all. With aliases each transaction is
    recorded under every ticker of the issuer, as the 8-K events are."""
    tickers: list[str] = []
    if aliases:
        tickers = aliases.get(issuer_cik(xml), [])
    out: list[dict] = []
    for r in parse_form4(xml):
        for sym in dict.fromkeys([r["symbol"], *tickers]):
            if not sym:
                continue
            out.append({
                "symbol": sym, "insider_name": r["insider_name"],
                "insider_role": r["insider_role"], "txn_date": r["txn_date"],
                "code": r["code"], "shares": r["shares"], "price": r["price"],
                "value": r["value"], "filed": filed,
                "ownership": r["ownership"], "accession": accession,
            })
    return out


_SCHEMA = {"symbol": "Utf8", "insider_name": "Utf8", "insider_role": "Utf8",
           "txn_date": "Utf8", "code": "Utf8", "shares": "Float64",
           "price": "Float64", "value": "Float64", "filed": "Utf8",
           "ownership": "Utf8", "accession": "Utf8"}


def _write_silver(rows: list[dict], root: Path, as_of: str) -> int:
    import polars as pl

    # A part file per call, not one `data.parquet` per day: the real-time
    # poller and the daily crawl both write today's partition, and a fixed
    # name let whichever ran last erase the other's rows from silver (the
    # serving table kept them, a rebuild from silver would not). The loader
    # reads every parquet file in the partition.
    import time
    out = root / "silver" / "insider_transactions" / f"dt={as_of}" / f"part-{time.time_ns()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(out)
    return len(rows)


def _bronze_dir(root: Path, as_of: str) -> Path:
    bdir = root / "bronze" / "edgar" / "insider_transactions" / f"dt={as_of}"
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def ingest_insider(ciks: list[str], as_of: str | None = None, data_dir=None,
                   limit: int = 20) -> int:
    """Per-CIK path (used for a fixed watchlist / seed fallback): fetch each issuer's
    recent Form 4 filings. Prefer `ingest_insider_filings` for market-wide runs."""
    import os

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    rows: list[dict] = []
    for cik in ciks:
        cik = str(cik).zfill(10)
        for f in sec.recent_filings(cik, "4", limit=limit):
            # primaryDocument is the XSL-rendered HTML; the raw XML is the basename.
            doc = f["primary_doc"].rsplit("/", 1)[-1]
            try:
                xml = sec.get_text(sec.doc_url(cik, f["accession"], doc))
                (bronze / f"{cik}__{f['accession']}.xml").write_text(xml)
                rows += insider_rows(xml, f["filing_date"],
                                    accession=f["accession"])
            except (ET.ParseError, OSError):
                continue
    return _write_silver(rows, root, as_of)


def ingest_insider_filings(filings: list[dict], as_of: str | None = None, data_dir=None,
                           done: list[dict] | None = None,
                           aliases: dict[str, list[str]] | None = None) -> int:
    """Accession-driven: fetch exactly the Form 4 filings discovered from the EDGAR
    daily index — one full-submission request each, no submissions.json/index.json.
    `filings` = [{cik, accession, filed}]. Returns transaction-row count.

    `done`, when given, collects the filings actually read. Only those may be
    marked seen: a fetch that failed is skipped here without an error, and
    marking the whole batch seen lost it for good — LEU's CFO's August Form 4
    was recorded as ingested and never retried, not even by a backfill."""
    import os

    from src.ingest.submission import ownership_xml

    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    rows: list[dict] = []
    for f in filings:
        cik, acc = str(f["cik"]).zfill(10), f["accession"]
        try:
            xml = ownership_xml(sec.full_submission(cik, acc))
            if not xml:
                continue
            (bronze / f"{cik}__{acc}.xml").write_text(xml)
            rows += insider_rows(xml, f.get("filed", ""), aliases, accession=acc)
        except (ET.ParseError, OSError):
            continue
        if done is not None:
            done.append(f)
    return _write_silver(rows, root, as_of)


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

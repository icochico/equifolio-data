"""Schedule 13D/13G (activist / >5% beneficial ownership) ingest.

Unlike Form 4 / 13F, 13D/G filings are HTML, not structured XML. But the cover
page uses SEC-mandated boilerplate rows that parse reliably:
    (11) AGGREGATE AMOUNT BENEFICIALLY OWNED ...  <shares>
    (13) PERCENT OF CLASS REPRESENTED BY ROW (11)  <pct>%
    CUSIP No. <cusip>
The CUSIP resolves the subject symbol (via cusip_map); the filer name comes from
the filer's submissions metadata (reliable), not the prose. A filing may list
several reporting persons — we take the largest stake.

`parse_13dg` is pure and fixture-tested; the orchestrator hits the network.
"""
from __future__ import annotations

import re
from pathlib import Path

from src.ingest import sec

_TAG = re.compile(r"<[^>]+>")
_PCT = re.compile(r"PERCENT OF CLASS[^%]{0,160}?([0-9]+(?:\.[0-9]+)?)\s*%", re.I)
_SHARES = re.compile(r"AGGREGATE AMOUNT BENEFICIALLY OWNED[^0-9]{0,80}?([0-9][0-9,]{2,})", re.I)
_CUSIP = re.compile(r"CUSIP\s*(?:No\.?|Number)?\s*[:#]?\s*([0-9A-Za-z]{6,9})", re.I)


def _text(html: str) -> str:
    t = _TAG.sub(" ", html)
    t = t.replace("&#160;", " ").replace("&nbsp;", " ").replace("&#9744;", " ")
    return re.sub(r"\s+", " ", t)


def filing_type(form: str) -> str:
    return "13D" if "13D" in form.upper() else "13G"


def parse_13dg(html: str, *, filer_name: str, form: str,
               cusip_map: dict[str, str]) -> list[dict]:
    """Cover-page HTML -> at most one activist_positions row (largest stake)."""
    plain = _text(html)
    pcts = [float(p) for p in _PCT.findall(plain)]
    if not pcts:
        return []
    cusip_m = _CUSIP.search(plain)
    cusip = (cusip_m.group(1) if cusip_m else "")[:9]
    shares = [int(s.replace(",", "")) for s in _SHARES.findall(plain)]
    return [{
        "symbol": cusip_map.get(cusip, ""),
        "filer_name": filer_name,
        "filing_type": filing_type(form),
        "pct_of_class": max(pcts),
        "shares": float(max(shares)) if shares else None,
    }]


def _recent_13dg(cik: str, limit: int) -> list[dict]:
    r = sec.submissions(cik).get("filings", {}).get("recent", {})
    forms = r.get("form", [])
    out: list[dict] = []
    for i, f in enumerate(forms):
        if f.startswith("SC 13D") or f.startswith("SC 13G"):
            out.append({"form": f, "accession": r["accessionNumber"][i],
                        "primary_doc": r["primaryDocument"][i],
                        "filing_date": r["filingDate"][i]})
            if len(out) >= limit:
                break
    return out


_SCHEMA = {"symbol": "Utf8", "filer_name": "Utf8", "filing_type": "Utf8",
           "pct_of_class": "Float64", "shares": "Float64", "filed": "Utf8"}


def _write_silver(rows: list[dict], root: Path, as_of: str) -> int:
    import polars as pl

    out = root / "silver" / "activist_positions" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(out)
    return len(rows)


def _bronze_dir(root: Path, as_of: str) -> Path:
    bdir = root / "bronze" / "edgar" / "activist_positions" / f"dt={as_of}"
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def ingest_activist(filer_ciks: list[str], cusip_map: dict[str, str] | None = None,
                    as_of: str | None = None, data_dir=None, limit: int = 8) -> int:
    """Per-CIK path (fixed watchlist / seed fallback): fetch each filer's recent
    13D/G filings. Prefer `ingest_activist_filings` for market-wide runs."""
    import os

    cusip_map = cusip_map or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    rows: list[dict] = []
    for cik in filer_ciks:
        cik = str(cik).zfill(10)
        name = sec.submissions(cik).get("name", "")
        for f in _recent_13dg(cik, limit):
            try:
                html = sec.get_text(sec.doc_url(cik, f["accession"], f["primary_doc"]))
                (bronze / f"{cik}__{f['accession']}.htm").write_text(html)
                for row in parse_13dg(html, filer_name=name, form=f["form"],
                                      cusip_map=cusip_map):
                    rows.append({**row, "filed": f["filing_date"]})
            except OSError:
                continue
    return _write_silver(rows, root, as_of)


def ingest_activist_filings(filings: list[dict], cusip_map: dict[str, str] | None = None,
                            as_of: str | None = None, data_dir=None) -> int:
    """Accession-driven: fetch exactly the 13D/G filings from the daily index — one
    full-submission request each; the cover-page HTML is extracted from it (no
    submissions.json/index.json). `filings` = [{cik, company, form, accession, filed}].
    Returns position-row count."""
    import os

    from src.ingest.submission import primary_html

    cusip_map = cusip_map or {}
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    as_of = as_of or ""
    bronze = _bronze_dir(root, as_of)

    rows: list[dict] = []
    for f in filings:
        cik, acc = str(f["cik"]).zfill(10), f["accession"]
        try:
            html = primary_html(sec.full_submission(cik, acc), "SC 13")
        except OSError:
            continue
        if not html:
            continue
        (bronze / f"{cik}__{acc}.htm").write_text(html)
        for row in parse_13dg(html, filer_name=f.get("company", ""),
                              form=f.get("form", ""), cusip_map=cusip_map):
            rows.append({**row, "filed": f.get("filed", "")})
    return _write_silver(rows, root, as_of)

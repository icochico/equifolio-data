"""Shared SEC EDGAR helpers: submissions index + document URLs.

EDGAR requires a descriptive User-Agent. `submissions(cik)` returns the filer's
recent-filings index; `recent_filings(cik, form)` filters it to a form type with
the accession + primary document, so the ownership scrapers can locate each XML.
Stdlib only.
"""
from __future__ import annotations

import json
import os
import urllib.request

UA = os.environ.get("SEC_USER_AGENT", "findata/0.1 (contact: dev@example.com)")


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (trusted host)
        return r.read()


def submissions(cik: str) -> dict:
    return json.loads(_get(f"https://data.sec.gov/submissions/CIK{cik.zfill(10)}.json"))


def recent_filings(cik: str, form: str, limit: int = 10) -> list[dict]:
    """Recent filings of `form` (e.g. '4', '13F-HR'), newest first."""
    r = submissions(cik).get("filings", {}).get("recent", {})
    forms = r.get("form", [])
    out: list[dict] = []
    for i, f in enumerate(forms):
        if f == form:
            out.append({
                "accession": r["accessionNumber"][i],
                "primary_doc": r["primaryDocument"][i],
                "filing_date": r["filingDate"][i],
                "report_date": r.get("reportDate", [""] * len(forms))[i],
            })
            if len(out) >= limit:
                break
    return out


def doc_url(cik: str, accession: str, doc: str) -> str:
    acc = accession.replace("-", "")
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{doc}"


def get_text(url: str) -> str:
    return _get(url).decode("utf-8", errors="replace")


def full_submission(cik: str, accession: str) -> str:
    """The complete SGML submission (`{accession}.txt`) for a filing — one request
    that carries every document, so accession-driven ingest needs no submissions.json
    or index.json lookup."""
    acc = accession.replace("-", "")
    return get_text(
        f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc}/{accession}.txt")

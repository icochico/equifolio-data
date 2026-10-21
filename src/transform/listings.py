"""When each company listed by IPO, read from its own filing history.

An IPO files a final prospectus (form 424B4) before any annual or quarterly
report, so the first 424B4 that precedes every 10-K, 10-Q, 20-F and 40-F in a
registrant's history dates its listing and names the document that describes
it. A company that was already reporting when it filed a 424B4 was raising
money, not listing.

A blank-check company lists by the same route, and a company that merged into
one keeps the SPAC's filing history under the operating company's name. The
SPAC's prospectus describes a shell, not the business, so neither counts:
SIC 6770, or a former name that was an acquisition corporation.

Fair value treats a company as newly listed for `IPO_WINDOW_DAYS` after this
date, measured from the day the value is computed.

Pure: `ipo_of` takes one registrant's submissions JSON; `build` reads the bulk
submissions archive and loads the table.
"""
from __future__ import annotations

import re
from datetime import date

#: A company is newly listed for a year after its IPO.
IPO_WINDOW_DAYS = 365

_PERIODIC = {"10-K", "10-K405", "10-KT", "10-Q", "20-F", "40-F"}
_SPAC_NAME = re.compile(r"\bacquisition\b|\bmerger\b|\bspac\b|\bblank\s+check\b", re.I)


def _filings(*pages: dict) -> list[tuple[str, str, str, str]]:
    out = []
    for page in pages:
        forms = page.get("form", [])
        out += zip(forms, page.get("filingDate", []), page.get("accessionNumber", []),
                   page.get("primaryDocument", [""] * len(forms)))
    return sorted(out, key=lambda f: (f[1], f[0] != "424B4"))


def ipo_of(sub: dict, older: list[dict] | None = None) -> dict | None:
    """{ipo_date, accession, primary_doc} for a registrant that listed by IPO,
    from its submissions JSON, else None. `older` are the overflow pages
    (`CIK…-submissions-001.json`): the main file holds only the latest 1,000
    filings, and a busy filer's IPO falls off it within a year or two —
    CoreWeave's 424B4 of March 2025 had by October 2026."""
    if str(sub.get("sic") or "") == "6770":
        return None
    if any(_SPAC_NAME.search(n.get("name") or "") for n in sub.get("formerNames") or []):
        return None
    for form, filed, accession, doc in _filings(sub.get("filings", {}).get("recent", {}), *(older or [])):
        if form in _PERIODIC:
            return None
        if form == "424B4":
            return {"ipo_date": date.fromisoformat(filed), "accession": accession, "primary_doc": doc}
    return None


def newly_listed(ipo_date: date | None, as_of: date) -> bool:
    """Listed by IPO less than a year before `as_of`."""
    return ipo_date is not None and 0 <= (as_of - ipo_date).days < IPO_WINDOW_DAYS


def build(ch, as_of: str, data_dir: str | None = None) -> int:  # pragma: no cover - lake + db
    """Read the newest bulk submissions archive and load `listings`."""
    import glob
    import json
    import os
    import zipfile
    from pathlib import Path

    import polars as pl

    from src.load import clickhouse

    root = data_dir or os.environ.get("DATA_DIR", "./data")
    archives = sorted(glob.glob(os.path.join(root, "bronze", "sec", "submissions", "dt=*", "submissions.zip")))
    if not archives:
        raise FileNotFoundError("no bulk submissions archive under bronze/sec/submissions")
    started = ch.query("SELECT now()").result_rows[0][0]
    ciks = ch.query("SELECT cik, argMax(symbol, filed) FROM financials_std WHERE cik > 0 "
                    "GROUP BY cik").result_rows
    rows = []
    with zipfile.ZipFile(archives[-1]) as z:
        names = set(z.namelist())
        for cik, symbol in ciks:
            name = f"CIK{int(cik):010d}.json"
            if name not in names:
                continue
            sub = json.loads(z.read(name))
            older = [json.loads(z.read(f["name"])) for f in sub.get("filings", {}).get("files") or []
                     if f.get("name") in names]
            hit = ipo_of(sub, older)
            if hit:
                rows.append({"symbol": symbol, "cik": int(cik), **hit, "as_of": date.fromisoformat(as_of)})
    out = Path(root) / "silver" / "listings" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={"symbol": pl.Utf8, "cik": pl.Int64, "ipo_date": pl.Date,
                               "accession": pl.Utf8, "primary_doc": pl.Utf8,
                               "as_of": pl.Date}).write_parquet(out)
    n = clickhouse.load(ch, "listings", as_of)
    clickhouse.replace_older(ch, "listings", started, n)
    return n

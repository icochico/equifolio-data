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

#: The registrants with filed statements, and each one's ticker. Not a
#: prospectus's rows bridged into financials_std (prospectus_financials.bridge):
#: a company with only those has filed nothing, and is looked up live until it
#: does. Counted as filed, it was read from the weekly bulk archive alone, and
#: a listing the archive predates dropped out of `listings` until the next one.
FILED_CIKS_SQL = ("SELECT cik, argMax(symbol, filed) FROM financials_std WHERE cik > 0 "
                  "AND NOT startsWith(tag, 'prospectus:') GROUP BY cik")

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


#: Forms that register shares for sale. A registrant that filed one within the
#: year and no annual or quarterly report since is on its way to a listing.
_REGISTRATION = {"S-1", "S-1/A", "F-1", "F-1/A", "424B1", "424B4"}

#: Live submissions lookups one run may make (each is an SEC request).
LIVE_LOOKUPS = 300


def in_registration(sub: dict, as_of: date) -> bool:
    """Whether a registrant with no filed statements may have listed since its
    submissions were archived: a registration within the year, no annual or
    quarterly report, not a blank check. Its live history then says.

    Anthropic's S-1/As were in the 16 November 2026 bulk archive, its 424B4 of
    19 November was not, and with no 10-Q it had no statements to put it among
    the candidates, so the listing went unseen until its first report."""
    if str(sub.get("sic") or "") == "6770":
        return False
    filings = _filings(sub.get("filings", {}).get("recent", {}))
    if any(form in _PERIODIC for form, *_ in filings):
        return False
    return any(form in _REGISTRATION and 0 <= (as_of - date.fromisoformat(filed)).days < IPO_WINDOW_DAYS
               for form, filed, *_ in filings)


def unfiled(universe: list[dict], filed: set[int]) -> dict[int, str]:
    """{cik: ticker} of the symbol universe's registrants with no filed
    statements: a company that has just listed, before its first 10-Q."""
    out: dict[int, str] = {}
    for row in universe:
        cik, ticker = int(row.get("cik") or 0), row.get("ticker") or ""
        if cik and ticker and cik not in filed and cik not in out:
            out[cik] = ticker
    return out


def newly_listed(ipo_date: date | None, as_of: date) -> bool:
    """Listed by IPO less than a year before `as_of`."""
    return ipo_date is not None and 0 <= (as_of - ipo_date).days < IPO_WINDOW_DAYS


def build(ch, as_of: str, data_dir: str | None = None,
          universe: list[dict] | None = None) -> int:  # pragma: no cover - lake + db
    """Read the newest bulk submissions archive and load `listings`.

    `universe` (the symbol table) adds the registrants with no filed
    statements yet; one still in registration in the archive is looked up live,
    since it may have listed after the archive was taken."""
    import glob
    import json
    import os
    import zipfile
    from pathlib import Path

    import polars as pl

    from src.ingest import sec
    from src.load import clickhouse

    root = data_dir or os.environ.get("DATA_DIR", "./data")
    archives = sorted(glob.glob(os.path.join(root, "bronze", "sec", "submissions", "dt=*", "submissions.zip")))
    if not archives:
        raise FileNotFoundError("no bulk submissions archive under bronze/sec/submissions")
    started = ch.query("SELECT now()").result_rows[0][0]
    ciks = ch.query(FILED_CIKS_SQL).result_rows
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
        lookups = 0
        today = date.fromisoformat(as_of)
        for cik, symbol in unfiled(universe or [], {int(c) for c, _ in ciks}).items():
            name = f"CIK{cik:010d}.json"
            sub = json.loads(z.read(name)) if name in names else None
            hit = ipo_of(sub) if sub else None
            if not hit and (sub is None or in_registration(sub, today)) and lookups < LIVE_LOOKUPS:
                lookups += 1
                try:
                    hit = ipo_of(sec.submissions(str(cik)))
                except Exception:  # noqa: BLE001 - one registrant must not stop the run
                    hit = None
            if hit:
                rows.append({"symbol": symbol, "cik": cik, **hit, "as_of": today})
    out = Path(root) / "silver" / "listings" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows, schema={"symbol": pl.Utf8, "cik": pl.Int64, "ipo_date": pl.Date,
                               "accession": pl.Utf8, "primary_doc": pl.Utf8,
                               "as_of": pl.Date}).write_parquet(out)
    n = clickhouse.load(ch, "listings", as_of)
    clickhouse.replace_older(ch, "listings", started, n)
    return n

"""EDGAR daily index: every filing disseminated on a date, by form type.

    https://www.sec.gov/Archives/edgar/daily-index/YYYY/QTRn/form.YYYYMMDD.idx

This is how ownership ingest goes market-wide: instead of a hardcoded watchlist of
filer CIKs, discover *all* filers of a form type (Form 4, 13F-HR, SC 13D/G) that
filed on the run date. `parse_daily_index` is pure and fixture-tested; `fetch_*`
hit the network. Weekends/holidays have no file (404) -> empty.
"""
from __future__ import annotations

import re
from datetime import date

from src.ingest import sec

_SEP = re.compile(r"^-{5,}")          # the dashed line ending the header block
_SPLIT = re.compile(r"\s{2,}")         # fields are separated by runs of 2+ spaces
_ACCESSION = re.compile(r"(\d{10}-\d{2}-\d{6})")


def parse_daily_index(text: str) -> list[dict]:
    """Parse a form.*.idx into rows {form, company, cik, accession, date}.

    Fields (Form Type | Company | CIK | Date Filed | File Name) are fixed-width and
    reliably separated by 2+ spaces. Parse from the right (filename/date/cik have no
    internal spaces) so multi-word form types ('SC 13D/A') and company names survive.
    """
    out: list[dict] = []
    started = False
    for line in text.splitlines():
        if not started:
            if _SEP.match(line.strip()):
                started = True
            continue
        parts = _SPLIT.split(line.strip())
        if len(parts) < 5:
            continue
        form, filename = parts[0], parts[-1]
        date_filed, cik = parts[-2], parts[-3]
        company = " ".join(parts[1:-3])
        if not cik.isdigit() or not date_filed.isdigit():
            continue
        m = _ACCESSION.search(filename)
        if not m:
            continue
        out.append({"form": form, "company": company, "cik": cik,
                    "accession": m.group(1), "date": date_filed})
    return out


def _index_url(d: date) -> str:
    q = (d.month - 1) // 3 + 1
    return (f"https://www.sec.gov/Archives/edgar/daily-index/{d.year}/QTR{q}/"
            f"form.{d:%Y%m%d}.idx")


def fetch_daily_index(d: date) -> list[dict]:
    """All filings disseminated on `d`. Empty on a non-filing day (404)."""
    try:
        text = sec.get_text(_index_url(d))
    except Exception:  # noqa: BLE001 - weekend/holiday 404 or transient
        return []
    return parse_daily_index(text)


def fetch_daily_index_strict(d: date) -> list[dict] | None:
    """Like `fetch_daily_index`, but a failure is `None`, not `[]`.

    Only a 404 means "nothing was filed" (weekends, holidays, a day not yet
    published). A caller deciding what to SKIP must not read an outage as an
    empty day."""
    import urllib.error

    try:
        text = sec.get_text(_index_url(d))
    except urllib.error.HTTPError as e:
        return [] if e.code == 404 else None
    except Exception:  # noqa: BLE001
        return None
    return parse_daily_index(text)


def filings_for(d: date, forms: set[str]) -> list[dict]:
    """Filings on `d` whose form is one of `forms` (exact match, case-insensitive)."""
    want = {f.upper() for f in forms}
    return [r for r in fetch_daily_index(d) if r["form"].upper() in want]


def ciks_for(d: date, forms: set[str], *, limit: int | None = None) -> list[str]:
    """Distinct filer CIKs that filed one of `forms` on `d`, in first-seen order.
    `limit` caps the count (bounds a market-wide run); None = all."""
    seen: set[str] = set()
    out: list[str] = []
    for r in filings_for(d, forms):
        cik = r["cik"].zfill(10)
        if cik not in seen:
            seen.add(cik)
            out.append(cik)
            if limit is not None and len(out) >= limit:
                break
    return out

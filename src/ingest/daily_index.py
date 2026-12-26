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
        # The quarterly full index prints the date 2026-12-11, the daily
        # index 20261211; rows read the daily index's way either way.
        date_filed = date_filed.replace("-", "")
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


#: The quarterly full index, per (year, quarter): (when read, rows by date,
#: newest date listed). SEC stopped publishing daily-index files after
#: 4 December 2026 (every later one answers 403 S3 AccessDenied, which `sec`
#: reads as 404) while the quarterly full index kept listing every filing, so
#: a day with no daily file is read from it. Class shares, revenue breakdown,
#: Form 4, 13F and activist filings all found nothing from 7 December on.
_FULL_CACHE: dict[tuple[int, int], tuple[float, dict[str, list[dict]], str]] = {}

#: A day's filings reach the full index overnight; re-read it after this long.
_FULL_TTL_SECONDS = 3600


def _full_index_url(year: int, qtr: int) -> str:
    return f"https://www.sec.gov/Archives/edgar/full-index/{year}/QTR{qtr}/form.idx"


def _full_index(d: date) -> tuple[dict[str, list[dict]], str] | None:
    """The quarter's full index as {YYYYMMDD: rows} and the newest date it
    lists; None when it cannot be read. Kept for `_FULL_TTL_SECONDS`, so a run
    walking a week of days fetches it once."""
    import time

    key = (d.year, (d.month - 1) // 3 + 1)
    hit = _FULL_CACHE.get(key)
    if hit is not None and time.monotonic() - hit[0] < _FULL_TTL_SECONDS:
        return hit[1], hit[2]
    try:
        text = sec.get_text(_full_index_url(*key))
    except Exception:  # noqa: BLE001 - an unreadable full index is no answer
        return None
    by_day: dict[str, list[dict]] = {}
    for r in parse_daily_index(text):
        by_day.setdefault(r["date"], []).append(r)
    newest = max(by_day, default="")
    _FULL_CACHE[key] = (time.monotonic(), by_day, newest)
    return by_day, newest


def _from_full_index(d: date) -> list[dict] | None:
    """`d`'s filings from the full index: [] for a day it covers on which
    nothing was filed (a weekend), None when it does not cover `d` yet or
    cannot be read."""
    full = _full_index(d)
    if full is None:
        return None
    by_day, newest = full
    day = f"{d:%Y%m%d}"
    if day > newest:
        return None
    return by_day.get(day, [])


def fetch_daily_index(d: date) -> list[dict]:
    """All filings disseminated on `d`. Empty on a non-filing day (404).
    A day without a daily file is read from the quarter's full index."""
    try:
        text = sec.get_text(_index_url(d))
    except Exception:  # noqa: BLE001 - weekend/holiday 404 or transient
        return _from_full_index(d) or []
    return parse_daily_index(text)


def fetch_daily_index_strict(d: date) -> list[dict] | None:
    """Like `fetch_daily_index`, but a failure is `None`, not `[]`.

    Only a 404 means "nothing was filed" (weekends, holidays, a day not yet
    published). A caller deciding what to SKIP must not read an outage as an
    empty day. A day the quarter's full index covers is answered from it,
    whatever the daily file did."""
    import urllib.error

    try:
        text = sec.get_text(_index_url(d))
    except urllib.error.HTTPError as e:
        full = _from_full_index(d)
        if full is not None:
            return full
        return [] if e.code == 404 else None
    except Exception:  # noqa: BLE001
        return _from_full_index(d)
    return parse_daily_index(text)


def filings_for(d: date, forms: set[str]) -> list[dict]:
    """Filings on `d` whose form is one of `forms` (exact match, case-insensitive)."""
    want = {f.upper() for f in forms}
    return [r for r in fetch_daily_index(d) if r["form"].upper() in want]


#: Filings of one form family taken from a day, a bound on a runaway day. The
#: cap was 1,000 index rows, about 500 filings, which the 13G deadline of 16
#: November 2026 passed three times over.
MAX_FILINGS_PER_DAY = 10_000


def one_per_filing(rows: list[dict], cap: int | None = None) -> list[dict]:
    """The first row of each filing: the index lists one under every party to
    it (a Form 4's issuer and owner, a 13D's subject and filer). At most `cap`
    filings (OWNERSHIP_MAX_FILERS), and a cut is printed, never silent."""
    import os

    if cap is None:
        cap = int(os.environ.get("OWNERSHIP_MAX_FILERS", MAX_FILINGS_PER_DAY))
    unique: dict[str, dict] = {}
    for r in rows:
        unique.setdefault(r["accession"], r)
    if len(unique) > cap:
        print(f"[daily-index] {len(unique) - cap} of {len(unique)} filings left out: "
              f"over OWNERSHIP_MAX_FILERS ({cap})", flush=True)
    return list(unique.values())[:cap]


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

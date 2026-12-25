"""Near-real-time EDGAR filing ingestion.

The daily index only publishes end-of-day, so it can't deliver "updated minutes
after earnings". EDGAR's `action=getcurrent` Atom feed lists filings as they are
disseminated — typically visible within a few minutes of filing — which is what
this polls.

Flow: poll the feed for the form types we care about -> skip accessions already
seen (a durable watermark in Postgres, so restarts don't re-ingest) -> for each
new filing, ingest it via the existing accession-driven path (fundamentals for
10-Q/10-K, ownership for 4/13F/13D-G).

`parse_current_feed` is pure and fixture-tested; fetching goes through the
throttled `sec._get`.
"""
from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET

from src.ingest import sec

FEED_URL = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
            "&type={form}&company=&dateb=&owner=include&count={count}&start={start}&output=atom")

#: How far back one poll may page. Ten pages of a hundred entries is about five
#: hundred Form 4s (each is listed twice, issuer and owner): more than arrive in
#: any five minutes, even after the close.
MAX_PAGES = 10

_ATOM = "{http://www.w3.org/2005/Atom}"
_ACCNO = re.compile(r"accession-number=(\S+)")
_CIK = re.compile(r"\((\d{4,10})\)")
_FILED = re.compile(r"Filed:</b>\s*(\d{4}-\d{2}-\d{2})", re.I)
_ITEM = re.compile(r"Item\s+(\d+\.\d+)", re.I)

# Fundamentals-bearing periodic reports; everything else routes to ownership.
FUNDAMENTAL_FORMS = {"10-Q", "10-K", "10-Q/A", "10-K/A"}


def parse_current_feed(xml: str) -> list[dict]:
    """Atom feed -> [{form, company, cik, accession, filed, updated}], newest first."""
    root = ET.fromstring(xml)
    out: list[dict] = []
    for e in root.findall(f"{_ATOM}entry"):
        title = (e.findtext(f"{_ATOM}title") or "").strip()
        summary = (e.findtext(f"{_ATOM}summary") or "")
        entry_id = (e.findtext(f"{_ATOM}id") or "")
        acc = _ACCNO.search(entry_id)
        if not acc:
            continue
        form, _, rest = title.partition(" - ")
        cik = _CIK.search(rest)
        company = re.sub(r"\s*\(\d{4,10}\)\s*\(.*?\)\s*$", "", rest).strip()
        filed = _FILED.search(summary)
        out.append({
            "form": form.strip(),
            "company": company,
            "cik": (cik.group(1).zfill(10) if cik else ""),
            "accession": acc.group(1).strip(),
            "filed": filed.group(1) if filed else "",
            # An 8-K's items, from the feed itself: "2.02" is an earnings
            # release, known without opening the filing.
            "items": _ITEM.findall(summary),
            "updated": (e.findtext(f"{_ATOM}updated") or "").strip(),
        })
    return out


def fetch_current(form: str = "", count: int = 100, start: int = 0) -> list[dict]:
    """Live filings for a form type (blank = all forms). Empty on fetch failure."""
    try:
        # Quoted: "SCHEDULE 13D" went into the URL with its space, the request
        # was refused before it was sent, and no 13D or 13G ever came this way.
        url = FEED_URL.format(form=urllib.parse.quote_plus(form), count=count, start=start)
        return parse_current_feed(sec.get_text(url))
    except Exception as exc:  # noqa: BLE001 - a transient feed error must not kill the poller
        print(f"[realtime] feed {form or 'all'} unread: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
        return []


def fetch_since_seen(form: str, seen: set[str], count: int = 100,
                     max_pages: int = MAX_PAGES, fetch=None, lookup=None) -> list[dict]:
    """Every listed filing back to the first one already seen.

    One page was the whole poll, and after the close more than a page of Form
    4s arrives between two polls: a Cerebras Form 4 accepted at 16:21 ET had
    scrolled off before the next poll and waited a day for the daily index.
    Pages are read until one holds a seen accession (everything older was read
    by an earlier poll), a page comes back short, or `max_pages`.

    `lookup(accessions)` returns which of a page's accessions are already
    ingested (`pg.seen_among`); what it finds is added to `seen`, for
    `new_filings`. It asks about exactly the accessions read, where a window
    of the newest seen rows missed any filing a bulk run had pushed out of it.
    """
    fetch = fetch or fetch_current
    out: list[dict] = []
    for page in range(max_pages):
        rows = fetch(form, count, page * count)
        if lookup is not None and rows:
            seen |= lookup([r["accession"] for r in rows])
        out += rows
        if not rows or len(rows) < count or any(r["accession"] in seen for r in rows):
            break
    return out


def new_filings(filings: list[dict], seen: set[str]) -> list[dict]:
    """Filings whose accession isn't already ingested (dedup within the batch too)."""
    out, batch = [], set()
    for f in filings:
        acc = f["accession"]
        if acc and acc not in seen and acc not in batch:
            batch.add(acc)
            out.append(f)
    return out


def route(filings: list[dict]) -> dict[str, list[dict]]:
    """Split filings by the ingest path that handles them."""
    buckets: dict[str, list[dict]] = {"fundamentals": [], "insider_transactions": [],
                                      "institutional_holdings": [], "activist_positions": []}
    for f in filings:
        form = f["form"].upper()
        if form in FUNDAMENTAL_FORMS:
            buckets["fundamentals"].append(f)
        # Exactly: EDGAR's type=4 is a prefix match, so the feed carries 424B2,
        # 485BXT and 497 filings too. They hold no ownership document, were
        # never marked seen, and were downloaded again on every poll.
        elif form in ("4", "4/A"):
            buckets["insider_transactions"].append(f)
        elif form.startswith("13F-HR"):
            buckets["institutional_holdings"].append(f)
        # EDGAR has named them SCHEDULE 13D / 13G since December 2024.
        elif form.startswith(("SC 13", "SCHEDULE 13")):
            buckets["activist_positions"].append(f)
    return buckets

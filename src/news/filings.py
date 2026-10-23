"""Filing and earnings items from 8-Ks.

An 8-K is a legal notice, so the item is the SEC's own wording (the triggering
items) with a link to the filing. The one-sentence summary is model-written
from the filing text, validated by `writer`, and never repeats the release.
"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from src.news import earnings_comment
from src.news import items as news_items
from src.news import writer
from src.news.items import Item, Link, item_id

_log = logging.getLogger(__name__)

#: The SEC's wording for each 8-K item, as `eightk_events.items` stores it.
ITEM_CODES: dict[str, str] = {
    "Entry into a Material Definitive Agreement": "1.01",
    "Termination of a Material Definitive Agreement": "1.02",
    "Bankruptcy or Receivership": "1.03",
    "Mine Safety - Reporting of Shutdowns and Patterns of Violations": "1.04",
    "Material Cybersecurity Incidents": "1.05",
    "Completion of Acquisition or Disposition of Assets": "2.01",
    "Results of Operations and Financial Condition": "2.02",
    "Creation of a Direct Financial Obligation or an Obligation under an Off-Balance Sheet "
    "Arrangement of a Registrant": "2.03",
    "Triggering Events That Accelerate or Increase a Direct Financial Obligation or an Obligation "
    "under an Off-Balance Sheet Arrangement": "2.04",
    "Costs Associated with Exit or Disposal Activities": "2.05",
    "Material Impairments": "2.06",
    "Notice of Delisting or Failure to Satisfy a Continued Listing Rule or Standard; "
    "Transfer of Listing": "3.01",
    "Unregistered Sales of Equity Securities": "3.02",
    "Material Modification to Rights of Security Holders": "3.03",
    "Changes in Registrant's Certifying Accountant": "4.01",
    "Non-Reliance on Previously Issued Financial Statements or a Related Audit Report or "
    "Completed Interim Review": "4.02",
    "Changes in Control of Registrant": "5.01",
    "Departure of Directors or Certain Officers; Election of Directors; Appointment of Certain "
    "Officers; Compensatory Arrangements of Certain Officers": "5.02",
    "Amendments to Articles of Incorporation or Bylaws; Change in Fiscal Year": "5.03",
    "Temporary Suspension of Trading Under Registrant's Employee Benefit Plans": "5.04",
    "Amendments to the Registrant's Code of Ethics, or Waiver of a Provision of the Code of Ethics": "5.05",
    "Change in Shell Company Status": "5.06",
    "Submission of Matters to a Vote of Security Holders": "5.07",
    "Shareholder Director Nominations": "5.08",
    "ABS Informational and Computational Material": "6.01",
    "Regulation FD Disclosure": "7.01",
    "Other Events": "8.01",
    "Financial Statements and Exhibits": "9.01",
}

IMPORTANCE_BY_ITEM: dict[str, int] = {
    **dict.fromkeys(("1.03", "4.02"), 4),
    **dict.fromkeys(("2.02", "2.01", "2.06", "3.01", "1.05"), 3),
    **dict.fromkeys(("1.01", "2.05", "5.02"), 2),
    **dict.fromkeys(("8.01", "7.01", "2.03", "3.02"), 1),
}

RESULTS_ITEM = "2.02"
EXCERPT_CHARS = 6000
MAX_SUMMARY_CHARS = 160
_ET = ZoneInfo("America/New_York")
_BY_LOWER = {k.lower(): v for k, v in ITEM_CODES.items()}


def _norm(s: str) -> str:
    return s.replace("’", "'").strip().lower()


def codes(items_text: str) -> list[str]:
    """Item codes named in the SEC wording (parts joined by ' · '); unknown parts are skipped.
    A part matches a title it equals or abbreviates."""
    out = []
    for part in (items_text or "").split("·"):
        p = _norm(part)
        if not p:
            continue
        code = _BY_LOWER.get(p) or next(
            (c for t, c in _BY_LOWER.items() if t.startswith(p) or p.startswith(t)), None)
        if code:
            out.append(code)
    return out


def importance(items_text: str) -> int:
    return max((IMPORTANCE_BY_ITEM.get(c, 0) for c in codes(items_text)), default=0)


def _occurred_at(accepted_at, filed) -> datetime:
    """Naive UTC: EDGAR's acceptance time (naive = Eastern), else the filing date at 00:00 Eastern."""
    if accepted_at:
        if isinstance(accepted_at, str):
            accepted_at = datetime.fromisoformat(accepted_at)
        # EDGAR's acceptance time is US Eastern local time; the header carries no zone.
        if not accepted_at.tzinfo:
            accepted_at = accepted_at.replace(tzinfo=_ET)
        return accepted_at.astimezone(timezone.utc).replace(tzinfo=None)
    if isinstance(filed, str):
        filed = date.fromisoformat(filed)
    return datetime.combine(filed, time(0), tzinfo=_ET).astimezone(timezone.utc).replace(tzinfo=None)


def to_item(row: dict) -> Item:
    text = row["items"]
    return Item(
        id=item_id("sec", row["accession"]),
        kind="earnings" if RESULTS_ITEM in codes(text) else "filing",
        symbols=list(row["symbols"]),
        occurred_at=_occurred_at(row.get("accepted_at"), row["filed"]),
        title=text,
        summary="",
        source="sec",
        links=[Link(row["url"], "sec.gov")],
        importance=importance(text),
        author="sec",
        meta={"accession": row["accession"], "cik": int(row.get("cik") or 0)},
    )


_INSTRUCTIONS = (
    "Write one neutral sentence of at most 160 characters saying what this SEC Form 8-K reports. "
    "Put it in your own words: never reuse the release's headline or wording. Use only facts given; "
    "no figures unless they appear in the facts; no opinion, forecast or cause. "
    "Cite the fact ids you rely on.")


def summarise(item: Item, doc_text: str, complete, ch) -> str:
    facts = [writer.Fact("source", (doc_text or "")[:EXCERPT_CHARS], kind="source_text"),
             writer.Fact("filing", item.title, kind="filing")]
    out = writer.write("filing_summary", item.id, _INSTRUCTIONS, facts, max_sentences=1,
                       max_chars=MAX_SUMMARY_CHARS, complete=complete, ch=ch)
    return out[0].text if out else ""


def _cache_dir(data_dir: str | None = None) -> Path:  # pragma: no cover
    return Path(data_dir or os.environ.get("DATA_DIR", "./data")) / "bronze" / "sec" / "eightk_text"


def _default_docs(data_dir: str | None = None):  # pragma: no cover - network
    from src.transform import eightk_classify

    cache = _cache_dir(data_dir)
    return lambda cik, accession: eightk_classify.filing_docs(cik, accession, cache)


def _symbols_by_cik(ch) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for sym, cik in ch.query(
            "SELECT symbol, any(cik) FROM company_profiles FINAL WHERE cik > 0 GROUP BY symbol"
    ).result_rows:
        out.setdefault(int(cik), []).append(sym)
    return {k: sorted(v) for k, v in out.items()}


def _accepted(v) -> datetime | None:
    """`any()` over a NULL column answers the epoch; that is no acceptance time."""
    if isinstance(v, str):
        v = datetime.fromisoformat(v) if v else None
    return v if v and v.year > 1970 else None


def _rows(ch, since: date, until: date | None = None) -> list[dict]:
    res = ch.query(
        "SELECT accession, any(cik), any(company), toString(any(filed)), "
        "toString(any(accepted_at)), any(items), any(url), groupUniqArray(symbol) "
        "FROM eightk_events FINAL WHERE filed >= {since:Date} AND symbol != '' "
        + ("AND filed < {until:Date} " if until else "")
        + "GROUP BY accession ORDER BY accession",
        parameters={"since": since, **({"until": until} if until else {})}).result_rows
    return [dict(accession=a, cik=int(c), company=co, filed=date.fromisoformat(f[:10]),
                 accepted_at=_accepted(acc), items=it, url=u, event_symbols=sorted(s))
            for a, c, co, f, acc, it, u, s in res]


def _stored(ch, ids: list[str], *, summarised_only: bool) -> set[str]:
    if not ids:
        return set()
    return {r[0] for r in ch.query(
        "SELECT id FROM news_items FINAL WHERE source = 'sec' "
        + ("AND summary != '' " if summarised_only else "")
        + "AND id IN {ids:Array(String)}", parameters={"ids": ids}).result_rows}


def _build(r: dict, complete, docs, ch) -> Item:
    """The item for one 8-K row (symbols set), summarised from its documents when they can be read."""
    it = to_item(r)
    try:
        text = "\n\n".join(t for _, t in docs(r["cik"], r["accession"]))
    except Exception as exc:  # noqa: BLE001 - one filing must not stop the run
        _log.warning("news filings: no documents for %s: %s", r["accession"], type(exc).__name__)
        text = ""
    if text:
        it.summary = summarise(it, text, complete, ch)
    return it


def _store(ch, out: list[Item], complete) -> int:
    """Write the items, then comment on the quarters their results 8-Ks report."""
    written = news_items.write_items(ch, out)
    symbols = sorted({s for it in out if it.kind == "earnings" for s in it.symbols})
    if symbols:
        try:
            earnings_comment.run(ch, date.today(), symbols=symbols, complete=complete)
        except Exception as exc:  # noqa: BLE001 - the comment must not fail the filings run
            _log.warning("news filings: earnings comment failed: %s", type(exc).__name__)
    return written


def run(ch, since: date, complete=writer.DEFAULT, *, docs=None, data_dir: str | None = None,
        retry_empty: bool = True, until: date | None = None) -> int:
    """Store an item for each 8-K filed from `since` (up to but not including `until`, when given) that has none, or none with a summary.
    `docs(cik, accession)` returns the filing's (name, text) documents; it defaults to the
    eightk_classify cache, fetching through src.ingest.sec on a miss. With `retry_empty` False
    a stored item is final, so a failing model is not called every run. This is the daily-index
    path (eightk_events); the live path is `poll`, and both give an 8-K the same item id."""
    rows = _rows(ch, since, until)
    by_cik = _symbols_by_cik(ch)
    done = _stored(ch, [item_id("sec", r["accession"]) for r in rows], summarised_only=retry_empty)
    docs = docs or _default_docs(data_dir)
    out = []
    for r in rows:
        if item_id("sec", r["accession"]) in done:
            continue
        r["symbols"] = by_cik.get(r["cik"]) or r["event_symbols"]
        out.append(_build(r, complete, docs, ch))
    return _store(ch, out, complete)


# --- the live path: EDGAR's current 8-K feed ----------------------------------------

#: news_marks name the live poll records once it has read the feed and stored every new 8-K on it.
LIVE_MARK = "filings_live"
FEED_COUNT = 100
FEED_PAGES = 5


def _default_feed(count: int, start: int) -> list[dict]:  # pragma: no cover - network
    from src.ingest import realtime
    return realtime.fetch_current("8-K", count, start)


def _default_header(cik: int, accession: str) -> str:  # pragma: no cover - network
    from src.ingest import eightk, sec
    return sec.get_text(eightk.header_url(str(cik), accession))


def _feed_rows(feed, ch, count: int) -> tuple[list[dict], bool]:
    """(the 8-K entries on the feed's newest pages, whether the feed was read). Pages are read until
    one is short or holds an 8-K already stored, as `realtime.fetch_since_seen` does."""
    out: list[dict] = []
    for page in range(FEED_PAGES):
        rows = feed(count, page * count)
        out += rows
        stored = _stored(ch, [item_id("sec", r["accession"]) for r in rows if r.get("accession")],
                         summarised_only=False)
        if len(rows) < count or stored:
            break
    return out, bool(out)


def poll(ch, now: datetime, complete=writer.DEFAULT, *, feed=None, header=None, docs=None,
         count: int = FEED_COUNT, data_dir: str | None = None) -> int:
    """Store an item for each new 8-K on EDGAR's current feed filed by a company we cover, minutes
    after it is accepted: the daily index (`run`) holds a filing only two days later. Each item takes
    the SEC's item wording and acceptance time from the filing's own header (fetched through
    src.ingest.sec, throttled), and the same id as the daily-index path, so the sweep never duplicates
    it and rewrites it only while its summary is empty. An 8-K already stored is not fetched again.

    `feed(count, start)` lists the feed's entries (realtime.fetch_current) and `header(cik, accession)`
    returns a filing's header page. When the feed was read and every new 8-K stored, LIVE_MARK is
    recorded at `now`: why-it-moved relies on it before saying no filing explains a move."""
    feed = feed or _default_feed
    header = header or _default_header
    docs = docs or _default_docs(data_dir)
    entries, read = _feed_rows(feed, ch, count)
    if not read:
        _log.warning("news filings: the current 8-K feed was empty or unreadable")
        return 0
    by_cik = _symbols_by_cik(ch)
    seen: set[str] = set()
    fresh = []
    for e in entries:
        acc = e.get("accession") or ""
        if e.get("form", "").upper() != "8-K" or not acc or acc in seen:
            continue
        seen.add(acc)
        cik = int(e.get("cik") or 0)
        if cik in by_cik:
            fresh.append((cik, acc, e))
    done = _stored(ch, [item_id("sec", acc) for _, acc, _ in fresh], summarised_only=False)
    from src.ingest import eightk

    out, failed = [], 0
    for cik, acc, e in fresh:
        if item_id("sec", acc) in done:
            continue
        try:
            info = eightk.parse_header(header(cik, acc))
        except Exception as exc:  # noqa: BLE001 - one filing must not stop the poll; it is retried
            _log.warning("news filings: no header for %s: %s", acc, type(exc).__name__)
            failed += 1
            continue
        if not info["items"]:
            continue          # an 8-K naming no item: the daily-index path skips it too
        accepted = info["accepted_at"] or None
        row = dict(accession=acc, cik=cik, company=info["company"] or e.get("company", ""),
                   filed=date.fromisoformat(e.get("filed") or (accepted or "")[:10] or now.date().isoformat()),
                   accepted_at=accepted, items=" · ".join(info["items"]),
                   url=eightk.filing_url(str(cik), acc), symbols=by_cik[cik])
        out.append(_build(row, complete, docs, ch))
    written = _store(ch, out, complete)
    if not failed:
        news_items.mark(ch, LIVE_MARK, now)
    return written

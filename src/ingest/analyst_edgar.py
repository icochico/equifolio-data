"""Market-wide analyst placements via EDGAR full-text search.

Per-vendor hub discovery does not scale: it needs a hand-verified URL per
company (~8% hit rate on guessed paths), the company's own domain, and a human
decision per registration. That is fine for a handful of names and hopeless for
a market.

This inverts it. Instead of asking "where does company X publish its
placements?", ask "who announced a Magic Quadrant placement?" — EDGAR's
full-text search answers that across every filer at once, and every hit already
carries a CIK, which the symbol master maps to a ticker. No per-company
curation, no domain lookup, no registry entry.

The documents are EX-99.1 press-release exhibits, i.e. the same announcement
prose the hub extractor already parses, so `analyst_extract` is reused
unchanged. Attribution is a filing accession — a stronger citation than a
marketing page that can be edited or removed.

Coverage limit, stated plainly: this only sees announcements a company chose to
FILE. Many placements are announced by press release and never reach EDGAR, so
this complements the vendor hubs rather than replacing them.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from src.ingest import sec

FTS_URL = "https://efts.sec.gov/LATEST/search-index"

#: Phrases that identify a ranked analyst evaluation. Quoted so EDGAR matches
#: the phrase, not the words. Peer Insights is deliberately absent: it is not a
#: ranked evaluation and must never count (see is_leader_placement).
QUERIES: tuple[str, ...] = (
    '"Magic Quadrant"',
    '"Forrester Wave"',
    '"IDC MarketScape"',
    '"Leadership Compass"',
    '"Provider Lens"',
)

#: EDGAR full-text search refuses paging beyond this many results per query.
MAX_FROM = 9_900
PAGE_SIZE = 100

#: Legal-form noise in SEC company names, dropped so the name can act as the
#: alias the extractor looks for in prose ("SERVICENOW, INC." -> "ServiceNow").
_SUFFIX_RE = re.compile(
    r"[,\s]+(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|"
    r"llc|lp|holdings?|group|sa|nv|ag|se|/[a-z]{2}/?)\.?$",
    re.I,
)


@dataclass(frozen=True)
class Hit:
    """One full-text search result: a document inside a filing."""

    cik: str
    accession: str
    document: str
    form: str
    filed: str
    display_name: str

    @property
    def url(self) -> str:
        return sec.doc_url(self.cik, self.accession, self.document)


def company_aliases(name: str) -> tuple[str, ...]:
    """Names a filer is likely to call itself in its own press release.

    SEC names are legal names in caps; announcements use the trading name. For a
    name of three or more words the first two are offered as well, since "Palo
    Alto Networks Named a Leader" and "Palo Alto Named a Leader" both occur.
    Single words are never derived — "Palo" is a fragment, not a name, and an
    alias is used to decide where a category ends.
    """
    base = _SUFFIX_RE.sub("", (name or "").strip()).strip(" ,.")
    if not base:
        return ()
    pretty = base.title() if base.isupper() else base
    out = [pretty]
    words = pretty.split()
    if len(words) >= 3:
        out.append(" ".join(words[:2]))
    return tuple(out)


def _parse_id(raw_id: str) -> tuple[str, str]:
    """"0001178913-22-003323:exhibit_99-6.htm" -> (accession, document)."""
    accession, _, document = raw_id.partition(":")
    return accession, document


def parse_results(payload: dict) -> list[Hit]:
    """Search response -> hits. Pure, so paging/dedup stay testable offline."""
    out: list[Hit] = []
    for h in (payload.get("hits", {}) or {}).get("hits", []) or []:
        src = h.get("_source", {}) or {}
        ciks = src.get("ciks") or []
        if not ciks:
            continue
        accession, document = _parse_id(h.get("_id", ""))
        if not accession or not document:
            continue
        names = src.get("display_names") or []
        out.append(Hit(
            cik=str(ciks[0]).lstrip("0") or "0",
            accession=accession,
            document=document,
            form=src.get("file_type") or src.get("root_form") or "",
            filed=src.get("file_date") or "",
            display_name=(names[0] if names else ""),
        ))
    return out


def search(query: str, start: str | None = None, end: str | None = None,
           max_results: int = 1_000, fetcher=None) -> list[Hit]:
    """Paged full-text search for one phrase.

    Uses the shared SEC client so this inherits its throttle, User-Agent and
    retry policy rather than inventing a second, less polite one.
    """
    get = fetcher or (lambda u: sec.get_text(u))
    hits: list[Hit] = []
    seen: set[tuple[str, str]] = set()
    for offset in range(0, min(max_results, MAX_FROM), PAGE_SIZE):
        params = {"q": query, "from": offset, "size": PAGE_SIZE}
        if start:
            params["startdt"] = start
        if end:
            params["enddt"] = end
        payload = json.loads(get(f"{FTS_URL}?{urllib.parse.urlencode(params)}"))
        page = parse_results(payload)
        if not page:
            break
        for h in page:
            key = (h.accession, h.document)
            if key not in seen:       # the same exhibit can match several pages
                seen.add(key)
                hits.append(h)
        if len(page) < PAGE_SIZE:
            break
    return hits


def search_all(queries: tuple[str, ...] = QUERIES, start: str | None = None,
               end: str | None = None, max_results: int = 1_000,
               fetcher=None) -> list[Hit]:
    """Every report phrase, deduplicated — one exhibit can name several reports."""
    out: list[Hit] = []
    seen: set[tuple[str, str]] = set()
    for q in queries:
        for h in search(q, start, end, max_results, fetcher=fetcher):
            key = (h.accession, h.document)
            if key not in seen:
                seen.add(key)
                out.append(h)
    return out


def cik_to_symbol(rows: list[dict]) -> dict[str, tuple[str, str]]:
    """Symbol-master rows -> {cik: (ticker, name)}, for attributing hits.

    Keyed on the unpadded CIK because that is what full-text search returns.
    """
    out: dict[str, tuple[str, str]] = {}
    for r in rows:
        cik = str(r.get("cik", "")).lstrip("0")
        ticker = (r.get("ticker") or "").upper()
        if cik and ticker:
            out.setdefault(cik, (ticker, r.get("name", "")))
    return out


def placements_from_hit(hit: Hit, name: str = "", fetcher=None) -> list:
    """Extract placements from one filing document."""
    from src.transform.analyst_extract import extract_placements, html_to_text

    get = fetcher or sec.get_text
    text = html_to_text(get(hit.url))
    return extract_placements(text, company_aliases(name or hit.display_name))


#: How a filing-sourced row is attributed, alongside the hub kinds.
SOURCE_KIND = "sec_filing"

#: Where filing documents land, mirroring the hub scraper's layout.
SOURCE = "analyst_edgar"

#: Its own silver dataset, deliberately NOT the hubs' one: both feed the same
#: ClickHouse table (see load.clickhouse.DATASET_TABLE), but sharing a partition
#: path would mean whichever source ran last silently erased the other.
DATASET = "analyst_placements_edgar"


def _bronze_dir(data_dir, date: str):
    import os as _os

    root = Path(data_dir or _os.environ.get("DATA_DIR", "./data"))
    return root / "bronze" / SOURCE / DATASET / f"dt={date}"


def build_edgar_silver(as_of: str | None = None, data_dir=None, start: str | None = None,
                       end: str | None = None, max_results: int = MAX_FROM,
                       symbols: list[str] | None = None) -> dict:
    """Market-wide harvest: search -> bronze filings -> reviewed silver rows.

    Mirrors `analyst.build_silver` so both acquisition strategies land in the
    same dataset with the same review gate. Documents are written to bronze
    exactly as received, so every row stays re-derivable after an extraction fix
    — which matters more here than for hubs, since a filing cannot be re-fetched
    once EDGAR reorganises a path.
    """
    import json as _json
    import os as _os
    from datetime import UTC, datetime

    import polars as pl

    from src.ingest.symbols import fetch_symbols
    from src.transform.analyst_extract import extract_placements, html_to_text
    from src.transform.analyst_normalize import merge_documents, partition_for_review
    from src.transform.analyst_silver import placement_rows, review_rows, to_frame

    as_of = as_of or datetime.now(UTC).strftime("%Y-%m-%d")
    bdir = _bronze_dir(data_dir, as_of)
    bdir.mkdir(parents=True, exist_ok=True)

    master = cik_to_symbol(fetch_symbols())
    wanted = {s.upper() for s in symbols} if symbols else None

    hits = [h for h in search_all(start=start, end=end, max_results=max_results)
            if h.cik in master]
    if wanted:
        hits = [h for h in hits if master[h.cik][0] in wanted]

    per_symbol_docs: dict[str, dict[str, list]] = {}
    url_by_symbol: dict[str, str] = {}
    fetched = errors = 0
    for h in hits:
        ticker, name = master[h.cik]
        try:
            raw = sec.get_text(h.url)
        except Exception:
            errors += 1
            continue
        fetched += 1
        # Bronze is written exactly as received and never mutated.
        fname = f"{ticker}__{h.accession}__{h.document}".replace("/", "_")
        (bdir / fname).write_text(raw, encoding="utf-8")
        per_symbol_docs.setdefault(ticker, {})[fname] = extract_placements(
            html_to_text(raw), company_aliases(name or h.display_name))
        url_by_symbol.setdefault(ticker, h.url)

    frames, review, per_symbol = [], [], {}
    for ticker, docs in sorted(per_symbol_docs.items()):
        accepted, pending = partition_for_review(ticker, merge_documents(docs))
        rows = placement_rows(ticker, accepted, source_url=url_by_symbol.get(ticker, ""),
                              source_kind=SOURCE_KIND)
        frames.append(to_frame(rows))
        review.extend(review_rows(pending))
        per_symbol[ticker] = {"served": len(rows), "held": len(pending)}

    combined = pl.concat(frames) if frames else to_frame([])
    out = (Path(data_dir or _os.environ.get("DATA_DIR", "./data"))
           / "silver" / DATASET / f"dt={as_of}" / "data.parquet")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    combined.write_parquet(tmp)
    _os.replace(tmp, out)

    (bdir / "_manifest.json").write_text(_json.dumps({
        "as_of": as_of, "hits": len(hits), "fetched": fetched, "errors": errors,
        "symbols": len(per_symbol_docs),
    }, indent=2))

    return {"hits": len(hits), "fetched": fetched, "errors": errors,
            "symbols": per_symbol, "rows": combined.height, "held": len(review),
            "path": str(out)}


__all__ = [
    "FTS_URL", "QUERIES", "PAGE_SIZE", "MAX_FROM", "SOURCE_KIND", "Hit",
    "company_aliases", "parse_results", "search", "search_all", "cik_to_symbol",
    "placements_from_hit", "build_edgar_silver",
]
